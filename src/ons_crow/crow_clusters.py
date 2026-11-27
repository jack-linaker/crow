"""The crow script for clustered data.

Before running the script, please edit the corresponding configuration
file.
"""

import configparser
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import TracebackType
from typing import Literal, NamedTuple, override

import pandas as pd

IN_PROGRESS_SUFFIX = "_IN_PROGRESS"
DONE_SUFFIX = "_DONE"
DEFAULT_FONT_SIZE = 10
MIN_RECORDS_FOR_MATCH = 2
REQUIRED_CONFIG = {
    "custom_settings": ("comment_box", "comment_values"),
    "column_mapping": (),
    "id_columns": ("cluster_id", "record_id"),
}


class SessionPaths(NamedTuple):
    """The three files involved in one matching session."""

    original: Path
    working: Path
    completed: Path


class CaseSensitiveConfigParser(configparser.ConfigParser):
    """A ConfigParser that preserves the case of option names."""

    def __init__(self) -> None:
        """Create the parser with ``%`` interpolation switched off."""
        super().__init__(interpolation=None)

    @override
    def optionxform(self, optionstr: str) -> str:
        """Return the option name without changing its case."""
        return optionstr


def resolve_session_paths(chosen_path: str | Path) -> SessionPaths:
    """Work out the working and completed paths for a chosen file.

    No files are touched.

    Parameters
    ----------
    chosen_path
        The path to the CSV chosen by the user.

    Returns
    -------
    The original, working, and completed paths for the session.
    """
    original = Path(chosen_path)
    base_name = original.stem

    for suffix in (IN_PROGRESS_SUFFIX, DONE_SUFFIX):
        if base_name.endswith(suffix):
            base_name = base_name.removesuffix(suffix)
            break

    return SessionPaths(
        original=original,
        working=original.with_name(f"{base_name}{IN_PROGRESS_SUFFIX}{original.suffix}"),
        completed=original.with_name(f"{base_name}{DONE_SUFFIX}{original.suffix}"),
    )


def diff_spans(reference: str, value: str) -> list[tuple[int, int]]:
    """Find where two strings differ.

    Returns
    -------
    A ``(start, end)`` pair for each run of differing characters, with
    ``end`` not included.
    """
    spans: list[tuple[int, int]] = []
    start: int | None = None
    common_length = min(len(reference), len(value))

    for position in range(common_length):
        if reference[position] != value[position]:
            if start is None:
                start = position
        elif start is not None:
            spans.append((start, position))
            start = None

    if start is not None:
        spans.append((start, common_length))

    if len(reference) != len(value):
        spans.append((common_length, max(len(reference), len(value))))

    return spans


def validate_config(settings: configparser.ConfigParser) -> str | None:
    """Check that the configuration has everything crow needs.

    Returns
    -------
    An error message if the configuration is invalid, otherwise
    ``None``.
    """
    errors = []

    for section, options in REQUIRED_CONFIG.items():
        if not settings.has_section(section):
            errors.append(f"Missing section: [{section}]")
            continue

        errors.extend(
            f"Missing option '{option}' in [{section}]"
            for option in options
            if not settings.has_option(section, option)
        )

    if not errors:
        if not settings["column_mapping"]:
            errors.append("[column_mapping] must list at least one column.")

        try:
            settings.getboolean("custom_settings", "comment_box")
        except ValueError:
            errors.append("comment_box must be 1/0, yes/no, or true/false.")

    return "\n".join(errors) or None


def validate_data(
    data: pd.DataFrame,
    *,
    record_id_col: str,
    cluster_id_col: str,
    display_columns: list[str],
) -> str | None:
    """Check that the input data contains valid identifiers.

    Returns
    -------
    An error message if validation fails, otherwise ``None``.
    """
    if data.empty:
        return "No data found in selected CSV."

    required_columns = {record_id_col, cluster_id_col, *display_columns}
    missing_columns = required_columns - set(data.columns)
    if missing_columns:
        return f"Missing required columns: {', '.join(sorted(missing_columns))}"

    errors = []

    if "__cluster_sequential_number" in data.columns:
        errors.append(
            "The input contains a reserved column: __cluster_sequential_number."
        )

    record_ids = data[record_id_col]
    if record_ids.str.contains(",", regex=False).any():
        errors.append(f"The {record_id_col} column contains IDs with commas.")
    if record_ids.eq("").any():
        errors.append(f"The {record_id_col} column contains blank IDs.")
    if record_ids.duplicated().any():
        errors.append(f"The {record_id_col} column contains duplicate IDs.")
    if data[cluster_id_col].eq("").any():
        errors.append(f"The {cluster_id_col} column contains blank cluster IDs.")

    return "\n".join(errors) or None


def rows_in_cluster(data: pd.DataFrame, cluster: int) -> list[int]:
    """Get the row labels of the records in a cluster."""
    return data.index[data["__cluster_sequential_number"] == cluster].to_list()


def format_font(size: int, *, bold: bool = False) -> str:
    """Get the font string for the given size and weight."""
    weight = " bold" if bold else ""
    return f"Helvetica {size}{weight}"


def release_file_from_paths(paths: SessionPaths) -> bool:
    """Undo the in-progress rename.

    Returns
    -------
    ``True`` if the file was released, otherwise ``False``.
    """
    if paths.working == paths.original or not paths.working.exists():
        return True
    if paths.original.exists():
        return False

    paths.working.rename(paths.original)
    return True


class Crow(tk.Tk):
    """A window that allows users to clerically review records.

    The app starts with no file loaded. A file is chosen from the File
    menu, which calls :meth:`open_file`.
    """

    def __init__(self, settings: configparser.ConfigParser) -> None:
        """Initialise the Crow app with no file loaded."""
        super().__init__()
        self.settings = settings

        # State that only exists once a file has been loaded.
        self.paths: SessionPaths | None = None
        self.data: pd.DataFrame | None = None
        self.saved_data: pd.DataFrame | None = None
        self.current_cluster = 0
        self.n_clusters = 0
        self.current_rows: list[int] = []
        self.is_resumed = False
        self.saved_path: Path | None = None
        self.match_done: ttk.Label | None = None

        # Display options.
        self.text_size = DEFAULT_FONT_SIZE
        self.is_bold = False
        self.show_hide_diff = False

        # The names of the tags that highlight differences, by column.
        self.tags_container: dict[str, list[str]] = {}

        # The widgets for the records currently on screen, rebuilt on
        # every redraw. record_cells[v] maps a column name to the Text
        # widget for the v-th record in the cluster.
        self.record_cells: list[dict[str, tk.Text]] = []
        self.row_check_vars: list[tk.IntVar] = []
        self.row_checkbuttons: list[tk.Checkbutton] = []

        self.title("Crow")

        # Create a protocol for if user presses the 'X' (top right).
        self.protocol("WM_DELETE_WINDOW", self.on_exit)

        style = ttk.Style()
        style.configure(".", font=("Helvetica", f"{self.text_size}"))
        style.configure("grey.TSeparator", background="Wheat4")

        self._build_menu()
        self._build_layout()
        self.update_gui()

    def _build_menu(self) -> None:
        """Create the menu bar and its keyboard shortcuts."""
        self.menu_bar = tk.Menu(self)
        self.configure(menu=self.menu_bar)
        self.file_menu = tk.Menu(self.menu_bar, tearoff=False)
        self.menu_bar.add_cascade(label="File", menu=self.file_menu)
        self.file_menu.add_command(
            label="Open", command=self.open_file, accelerator="Ctrl+O"
        )
        self.file_menu.add_command(
            label="Save", command=self.save, accelerator="Ctrl+S", state="disabled"
        )
        self.file_menu.add_command(
            label="Close",
            command=self.close_file,
            accelerator="Ctrl+W",
            state="disabled",
        )
        self.file_menu.add_separator()
        self.file_menu.add_command(
            label="Exit", command=self.on_exit, accelerator="Alt+F4"
        )
        self.bind("<Control-o>", lambda _event: self.open_file() or "break")
        self.bind("<Control-s>", lambda _event: self.save() or "break")
        self.bind("<Control-w>", lambda _event: self.close_file() or "break")

    def _build_layout(self) -> None:
        """Create the window size, frames, canvas, and scrollbars."""
        # Set the window size to 90% of screen width and 50% of screen
        # height.
        width = int(self.winfo_screenwidth() * 0.9)
        height = int(self.winfo_screenheight() * 0.5)
        self.geometry(f"{width}x{height}")

        # Configure the grid layout to make sure the record frame can
        # expand to fill the window.
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Create the tool frame.
        self.tool_frame = ttk.LabelFrame(self, text="Tools")
        self.tool_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=10)

        # Create a container to hold the scrollable canvas that will
        # contain the record frame.
        self.record_container = ttk.Labelframe(self, text="Records")
        self.record_container.grid(row=1, column=0, padx=10, sticky="nsew")

        # Create the canvas and scrollbars. Attach the scrollbar
        # functionality to the canvas.
        self.canvas = tk.Canvas(self.record_container)
        self.vertical_scrollbar = ttk.Scrollbar(
            self.record_container, orient="vertical", command=self.canvas.yview
        )
        self.horizontal_scrollbar = ttk.Scrollbar(
            self.record_container, orient="horizontal", command=self.canvas.xview
        )
        self.canvas.configure(
            yscrollcommand=self.vertical_scrollbar.set,
            xscrollcommand=self.horizontal_scrollbar.set,
        )

        # Add the scrollbars and canvas to the window.
        self.vertical_scrollbar.pack(side="right", fill="y")
        self.horizontal_scrollbar.pack(side="bottom", fill="x")
        self.canvas.pack(side="left", fill="both", expand=True)

        # Create the record frame and place it in the canvas.
        self.record_frame = ttk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.record_frame, anchor="nw")
        self.record_frame.bind("<Configure>", self._on_record_frame_configure)

        # Bind the mousewheel to the scrolling.
        self.canvas.bind_all(
            "<MouseWheel>",
            lambda e: self.canvas.yview_scroll(-1 * int(e.delta / 120), "units"),
        )
        self.canvas.bind_all(
            "<Shift-MouseWheel>",
            lambda e: self.canvas.xview_scroll(-1 * int(e.delta / 120), "units"),
        )

        # Create the button frame.
        self.button_frame = ttk.Frame(self)
        self.button_frame.grid(row=2, column=0, padx=10, pady=10)

    @property
    def record_id_col(self) -> str:
        """The name of the column holding the unique record IDs."""
        return self.settings["id_columns"]["record_id"]

    @property
    def comment_box_enabled(self) -> bool:
        """Whether the config asks for a comment box."""
        return self.settings.getboolean("custom_settings", "comment_box")

    @property
    def record_columns(self) -> list[str]:
        """The data columns shown for each record, in display order."""
        return list(self.column_mapping)

    @property
    def is_finished(self) -> bool:
        """Whether a file is loaded and all clusters are decided."""
        return self.data is not None and self.current_cluster >= self.n_clusters

    @property
    def is_reviewing(self) -> bool:
        """Whether a file is loaded and still has clusters to decide."""
        return self.data is not None and not self.is_finished

    @property
    def can_go_back(self) -> bool:
        """Whether there is an earlier decision to step back to."""
        return self.data is not None and (
            self.current_cluster > 0 or self.current_num_cluster_decisions() > 0
        )

    @property
    def loaded_paths(self) -> SessionPaths:
        """The loaded file's paths. Only valid while a file is open."""
        if self.paths is None:
            msg = "No file is loaded."
            raise RuntimeError(msg)
        return self.paths

    @property
    def loaded_data(self) -> pd.DataFrame:
        """The loaded data. Only valid while a file is open."""
        if self.data is None:
            msg = "No file is loaded."
            raise RuntimeError(msg)
        return self.data

    @property
    def column_mapping(self) -> dict[str, str]:
        """Map each CSV column name to its display heading."""
        return dict(self.settings["column_mapping"])

    @property
    def has_unsaved_changes(self) -> bool:
        """Whether the loaded data differs from its last saved state."""
        return self.data is not None and (
            self.saved_data is None or not self.data.equals(self.saved_data)
        )

    @override
    def report_callback_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        _exc_tb: TracebackType | None,
        /,
    ) -> object:
        """Show unhandled errors in a dialog."""
        messagebox.showerror(
            "Unexpected error", f"{exc_type.__name__}: {exc_value}", parent=self
        )

    def abort_startup(self, message: str) -> None:
        """Show a start-up error over the main window, then close."""
        messagebox.showerror("Cannot start crow", message, parent=self)
        self.destroy()

    def open_file(self) -> None:
        """Ask the user for a CSV and load it.

        If a file is already loaded, the user is first asked whether to
        save it.
        """
        chosen_path = filedialog.askopenfilename(
            parent=self, filetypes=[("CSV files", "*.csv")]
        )
        if not chosen_path:
            return

        if self.paths is not None:
            chosen_paths = resolve_session_paths(chosen_path)

            # Do nothing if the selected file belongs to the current
            # session.
            if chosen_paths.working.resolve() == self.paths.working.resolve():
                messagebox.showinfo(
                    "Already open", "That file is already open.", parent=self
                )
                return

        if self.data is not None:
            if not self._ask_to_save():
                return
            self._clear_session()

        self.load_file(chosen_path)

    def _ask_to_save(self) -> bool:
        """Ask whether to save the loaded file.

        Returns
        -------
        ``False`` if the user cancelled or the save failed, in which
        case the current file should stay loaded.
        """
        if not self.has_unsaved_changes:
            self._discard_session()
            return True

        should_save = messagebox.askyesnocancel(
            "Save current file?",
            "Do you want to save your progress before closing this session?",
            parent=self,
        )

        if should_save is None:
            return False

        if should_save:
            return self._save()

        self._discard_session()
        return True

    def load_file(self, chosen_path: str | Path) -> None:
        """Claim, read, validate, and display the chosen file."""
        paths = resolve_session_paths(chosen_path)

        if paths.working != paths.original and paths.working.exists():
            messagebox.showerror(
                "File already in use",
                f"An in-progress file already exists:\n{paths.working}",
                parent=self,
            )
            return

        # Renaming first claims the file and fails if the file is open
        # in another program.
        if paths.working != paths.original:
            try:
                paths.original.rename(paths.working)
            except (PermissionError, FileNotFoundError):
                self._show_file_in_use()
                return

        try:
            data = pd.read_csv(paths.working, dtype=str, keep_default_na=False)
            error = validate_data(
                data,
                record_id_col=self.record_id_col,
                cluster_id_col=self.settings["id_columns"]["cluster_id"],
                display_columns=self.record_columns,
            )
            if error:
                self._release_file(paths)
                messagebox.showerror("Invalid input file", error, parent=self)
                return
            self._start_session(data, paths)
        except PermissionError:
            self._release_file(paths)
            self._show_file_in_use()
        except Exception:
            self._release_file(paths)
            raise

    def _start_session(self, data: pd.DataFrame, paths: SessionPaths) -> None:
        """Load a DataFrame into the app.

        If every record already has a decision (for example a file that
        was marked as done), the app starts in its finished state. The
        user can press Back to revisit and change decisions.
        """
        is_resumed = "Match" in data.columns

        if not is_resumed:
            data["Match"] = ""

        # Create a sequential cluster ID number from the cluster ID
        # variable.
        cluster_var = self.settings["id_columns"]["cluster_id"]
        cluster_codes, unique_clusters = pd.factorize(data[cluster_var])
        data["__cluster_sequential_number"] = cluster_codes

        if self.comment_box_enabled and "Comments" not in data.columns:
            data["Comments"] = ""
        self.data = data
        self.saved_data = data.copy(deep=True)
        self.paths = paths
        self.is_resumed = is_resumed
        self.saved_path = None
        self.n_clusters = len(unique_clusters)

        # Start at the cluster of the first record without a match
        # decision, or past the last cluster if every record has one.
        is_blank = (data["Match"] == "").to_numpy()
        if is_blank.any():
            self.current_cluster = int(cluster_codes[is_blank.argmax()])
        else:
            self.current_cluster = self.n_clusters

        self.current_rows = rows_in_cluster(self.loaded_data, self.current_cluster)
        self.show_hide_diff = False
        self.update_gui()

    def _release_file(self, paths: SessionPaths) -> None:
        """Restore the original filename if it is available."""
        if not release_file_from_paths(paths):
            messagebox.showwarning(
                "Could not restore filename",
                "The original filename is already in use. The file remains at:\n"
                f"{paths.working}",
                parent=self,
            )

    def _show_file_in_use(self) -> None:
        """Tell the user the chosen file is open elsewhere."""
        messagebox.showerror(
            "File in use",
            "This clerical sample is open in another program. Please close it and try "
            "again.",
            parent=self,
        )

    def _on_record_frame_configure(self, _event: tk.Event) -> None:
        """Ensure scrollregion is as tall as the canvas."""
        x1, y1, x2, y2 = self.canvas.bbox("all")
        canvas_height = self.canvas.winfo_height()
        bottom = max(y2, canvas_height)
        self.canvas.configure(scrollregion=(x1, y1, x2, bottom))

    def draw_tool_frame(self) -> None:
        """Draw the tool frame and widgets."""
        # Once matching is finished only Back remains usable.
        review_state = "normal" if self.is_reviewing else "disabled"
        text_state = "disabled" if self.is_finished else "normal"

        # Configure the grid so the record counter can move to the right
        # of the tool frame.
        self.tool_frame.grid_columnconfigure(6, weight=1)
        highlighter_button = tk.Checkbutton(
            self.tool_frame,
            indicatoron=False,
            selectcolor="white",
            text="show/hide differences",
            font=format_font(self.text_size),
            command=self.toggle_differences,
            height=1,
            state=review_state,
            width=20,
        )
        highlighter_button.grid(row=0, column=0, padx=10, pady=5, sticky="ns")

        # This button is rebuilt on every redraw, so make it look
        # pressed again if differences are currently being shown.
        if self.show_hide_diff:
            highlighter_button.select()
        separator = ttk.Separator(self.tool_frame, orient="vertical")
        separator.grid(row=0, column=1, pady=5, sticky="ns")

        text_smaller_button = tk.Button(
            self.tool_frame,
            font=format_font(self.text_size),
            text="A-",
            height=1,
            width=3,
            command=lambda: self.change_font_size(-1),
            state=text_state,
        )
        text_smaller_button.grid(row=0, column=2, padx=(10, 0), pady=5, sticky="ns")
        text_bigger_button = tk.Button(
            self.tool_frame,
            font=format_font(self.text_size),
            text="A+",
            height=1,
            width=3,
            command=lambda: self.change_font_size(1),
            state=text_state,
        )
        text_bigger_button.grid(row=0, column=3, padx=2, pady=5, sticky="ns")
        bold_button = tk.Button(
            self.tool_frame,
            text="B",
            font=format_font(self.text_size, bold=True),
            height=1,
            width=3,
            command=self.make_text_bold,
            state=text_state,
        )
        bold_button.grid(row=0, column=4, pady=5, sticky="ns")

        # Current cluster counter.
        if self.data is not None:
            current = min(self.current_cluster + 1, self.n_clusters)
            count_msg = f"Cluster: {current} / {self.n_clusters}"
        else:
            count_msg = "Cluster: - / -"
        counter = ttk.Label(
            self.tool_frame, text=count_msg, font=format_font(self.text_size)
        )
        counter.grid(row=0, column=6, padx=10, sticky="e")

    def _grid_separator(
        self, row: int, columnspan: int, style: str = "TSeparator"
    ) -> None:
        """Draw a horizontal line across the record frame."""
        separator = ttk.Separator(self.record_frame, orient="horizontal", style=style)
        separator.grid(
            row=row,
            column=0,
            columnspan=columnspan,
            sticky="ns",
            ipadx=80 * columnspan * self.text_size / DEFAULT_FONT_SIZE,
            ipady=1,
        )

    def draw_record_frame(self) -> None:
        """Draw the record frame and widgets."""
        # The widgets from the previous draw have been destroyed, so
        # forget them.
        self.record_cells = [{} for _ in self.current_rows]
        self.row_check_vars = []
        self.row_checkbuttons = []

        if self.data is None:
            ttk.Label(
                self.record_frame,
                text="No file loaded. Select File > Open to begin.",
                font=format_font(self.text_size),
            ).grid(row=0, column=0, padx=20, pady=20)

            return
        data = self.data

        # Create column header labels and place all them on row 1,
        # column n.
        headers = list(self.column_mapping.values())
        for n, header in enumerate(headers, start=1):
            header_label = ttk.Label(
                self.record_frame,
                text=header,
                font=format_font(self.text_size, bold=True),
            )
            header_label.grid(row=1, column=n, sticky="w", padx=10, pady=3)

        # The separator under the headers spans the checkbox column and
        # one column per header.
        columnspan = len(headers) + 1
        self._grid_separator(row=2, columnspan=columnspan, style="grey.TSeparator")

        # Create one checkbox and row separator for each record.
        for v, row_label in enumerate(self.current_rows):
            check_var = tk.IntVar()
            checkbutton = tk.Checkbutton(self.record_frame, variable=check_var)

            if data.loc[row_label, "Match"] != "":
                checkbutton.config(state="disabled")
            checkbutton.grid(row=3 + (v * 2), column=0)
            self.row_check_vars.append(check_var)
            self.row_checkbuttons.append(checkbutton)
            self._grid_separator(row=4 + (v * 2), columnspan=columnspan)

        # Create the configured record columns.
        for n, column in enumerate(self.record_columns, start=1):
            for v, row_label in enumerate(self.current_rows):
                value = str(data.loc[row_label, column])
                text = tk.Text(self.record_frame, height=1, relief="flat", bg="gray93")
                text.insert("1.0", value)
                text.config(
                    width=len(value) + 10,
                    font=format_font(self.text_size, bold=self.is_bold),
                    state="disabled",
                )
                text.grid(row=3 + (v * 2), column=n, padx=10, pady=3, sticky="w")
                self.record_cells[v][column] = text

    def draw_button_frame(self) -> None:
        """Draw the button frame and widgets."""
        decide_state: Literal["normal", "disabled"] = (
            "normal" if self.is_reviewing else "disabled"
        )
        back_state: Literal["normal", "disabled"] = (
            "normal" if self.can_go_back else "disabled"
        )

        # Each button is (text, command, background colour, state).
        buttons = [
            (
                "Match",
                lambda: self.update_index(is_match=True),
                "DarkSeaGreen1",
                decide_state,
            ),
            (
                "No more matches",
                lambda: self.update_index(is_match=False),
                "light salmon",
                decide_state,
            ),
            ("Back", self.go_back, None, back_state),
            ("Select All", self.select_all_checkboxes, "LightBlue1", decide_state),
        ]

        for column, (text, command, colour, state) in enumerate(buttons):
            button = tk.Button(
                self.button_frame,
                text=text,
                font=format_font(self.text_size),
                command=command,
                state=state,
            )

            if colour is not None:
                button.configure(bg=colour)
            button.grid(row=0, column=column, padx=15, pady=10)

        # Add in the comment widget based on config option.
        if self.data is not None and self.comment_box_enabled:
            comment_label = ttk.Label(
                self.button_frame,
                text="Comment:",
                font=format_font(self.text_size, bold=True),
            )
            comment_label.grid(row=1, column=0, sticky="e")
            self.comment_entry = ttk.Combobox(self.button_frame, state=decide_state)
            self.comment_entry.grid(
                row=1, column=1, columnspan=3, sticky="sew", padx=5, pady=5
            )
            comment_values = self.settings["custom_settings"]["comment_values"]
            options = [v.strip() for v in comment_values.split(",") if v.strip()]
            if options:
                self.comment_entry["values"] = options

    def update_gui(self) -> None:
        """Redraw everything from the current state."""
        self.file_menu.entryconfig(
            "Save", state="normal" if self.data is not None else "disabled"
        )
        self.file_menu.entryconfig(
            "Close", state="normal" if self.data is not None else "disabled"
        )

        for frame in (self.button_frame, self.record_frame, self.tool_frame):
            for widget in frame.winfo_children():
                widget.destroy()
        self.draw_tool_frame()
        self.draw_record_frame()
        self.draw_button_frame()
        self._update_finished_label()

        # The old tags belonged to the widgets that were just destroyed.
        self.tags_container = {}

        # Re-apply the highlighting to the new records if it is switched
        # on. There is nothing to highlight once matching is finished.
        if self.show_hide_diff and self.current_rows:
            self._add_difference_tags()

    def make_text_bold(self) -> None:
        """Toggle text boldness."""
        self.is_bold = not self.is_bold
        self.update_gui()

    def change_font_size(self, delta: int) -> None:
        """Change the font size and redraw.

        Parameters
        ----------
        delta
            The number of points to add to the text size. Use a negative
            number to make the text smaller.
        """
        self.text_size += delta
        self.update_gui()

    def _ticked_record_ids(self) -> list[str]:
        """Get the IDs of the records ticked in the current cluster."""
        record_ids = self.loaded_data[self.record_id_col]

        return [
            str(record_ids[row_label])
            for check_var, row_label in zip(
                self.row_check_vars, self.current_rows, strict=True
            )
            if check_var.get()
        ]

    def current_num_cluster_decisions(self) -> int:
        """Count the records in the current cluster with a decision.

        A record has a decision once its ``Match`` value is not empty,
        whether it was matched or marked as having no match.

        Returns
        -------
        The number of records in the current cluster with a decision.
        """
        match_values = self.loaded_data["Match"].loc[self.current_rows]
        return len(match_values[match_values != ""])

    def _record_no_match(self) -> None:
        """Mark every undecided record in the cluster as a non-match."""
        data = self.loaded_data

        for i in self.current_rows:
            if data.loc[i, "Match"] == "":
                data.loc[i, "Match"] = "No match in cluster"

                if self.comment_box_enabled:
                    data.loc[i, "Comments"] = self.comment_entry.get()

    def _record_match(self, ticked_ids: list[str]) -> bool:
        """Record the ticked records as a match.

        Returns
        -------
        ``False`` if too few records were ticked, in which case nothing
        is recorded.
        """
        if len(ticked_ids) < MIN_RECORDS_FOR_MATCH:
            messagebox.showwarning(
                message="Two or more records must be selected to make a match.",
                parent=self,
            )
            return False

        match_text = "".join(f"{record_id}," for record_id in ticked_ids)
        data = self.loaded_data
        record_ids = data[self.record_id_col]
        undecided_rows: list[int] = []

        for i in self.current_rows:
            if data.loc[i, "Match"] != "":
                continue

            if str(record_ids[i]) in ticked_ids:
                data.loc[i, "Match"] = match_text

                if self.comment_box_enabled:
                    data.loc[i, "Comments"] = self.comment_entry.get()
            else:
                undecided_rows.append(i)

        # A single record left over has nothing to match with.
        if len(undecided_rows) == 1:
            data.loc[undecided_rows[0], "Match"] = "No match in cluster"

        return True

    def update_index(self, *, is_match: bool) -> None:
        """Record the decision and move on to the next cluster if done.

        Parameters
        ----------
        is_match
            ``True`` if the match button was pressed, ``False`` if the
            no more matches button was pressed.
        """
        if is_match:
            # Leave the screen alone so the ticks and comment are kept.
            if not self._record_match(self._ticked_record_ids()):
                return
        else:
            self._record_no_match()

        # Move on once every record in the cluster has a decision. If
        # that was the last cluster, the redraw also puts everything in
        # its finished state.
        if self.current_num_cluster_decisions() == len(self.current_rows):
            self.current_cluster += 1
            self.current_rows = rows_in_cluster(self.loaded_data, self.current_cluster)

        self.update_gui()

    def _update_finished_label(self) -> None:
        """Show the finished message once every cluster is decided."""
        if self.match_done is not None:
            self.match_done.destroy()
            self.match_done = None

        if self.is_finished:
            self.match_done = ttk.Label(
                self,
                text="Matching finished. Press Back to change decisions, or save "
                "your progress using File > Save.",
                foreground="red",
            )
            self.match_done.grid(row=1, column=0)

    def go_back(self) -> None:
        """Go back to the previous cluster."""
        # Update current_cluster IF there are no decisions in current
        # cluster.
        if self.current_num_cluster_decisions() == 0:
            self.current_cluster -= 1
            self.current_rows = rows_in_cluster(self.loaded_data, self.current_cluster)

        # Reset the cluster's decisions and comments to empty strings.
        data = self.loaded_data
        data.loc[self.current_rows, "Match"] = ""
        if self.comment_box_enabled:
            data.loc[self.current_rows, "Comments"] = ""

        # Redrawing also re-enables the match buttons and removes the
        # finished message when stepping back out of the finished state.
        self.update_gui()

    def select_all_checkboxes(self) -> None:
        """Tick every enabled row checkbox for the current cluster."""
        for checkbutton in self.row_checkbuttons:
            if str(checkbutton.cget("state")) == "normal":
                checkbutton.select()

    def toggle_differences(self) -> None:
        """Show or hide the highlighting of record value differences."""
        if self.show_hide_diff:
            self._remove_difference_tags()
        else:
            self._add_difference_tags()

    def _add_difference_tags(self) -> None:
        """Highlight how each record differs from the first one."""
        self.show_hide_diff = True
        data = self.loaded_data

        for col in self.record_columns:
            reference_value = str(data.loc[self.current_rows[0], col])

            for n, row_label in enumerate(self.current_rows[1:], start=1):
                value = str(data.loc[row_label, col])
                text = self.record_cells[n][col]
                spans = diff_spans(reference_value, value)

                for tag_number, (start, end) in enumerate(spans):
                    tag = f"{col}_diff{tag_number}"
                    tags = self.tags_container.setdefault(col, [])

                    if tag not in tags:
                        tags.append(tag)
                    text.tag_add(tag, f"1.{start}", f"1.{end}")
                    text.tag_configure(tag, background="yellow", foreground="black")

    def _remove_difference_tags(self) -> None:
        """Remove the difference highlighting from every record."""
        for cells in self.record_cells[1:]:
            for col, tags in self.tags_container.items():
                for tag in tags:
                    cells[col].tag_remove(tag, "1.0", "end")
        self.show_hide_diff = False

    def close_file(self) -> None:
        """Close the current file without quitting the application."""
        if self.data is None:
            return

        if self._ask_to_save():
            self._clear_session()

    def save(self) -> None:
        """Save the current progress without closing the application."""
        if self.data is not None:
            self._save()

    def _save(self) -> bool:
        """Write the current progress to disk.

        Returns
        -------
        ``True`` if the file was saved, or ``False`` if it could not be
        written because it is open in another program.
        """
        paths = self.loaded_paths
        target = paths.completed if self.is_finished else paths.working
        previous = self.saved_path or paths.working

        if target.exists() and target != previous:
            messagebox.showerror(
                "File already exists",
                f"Cannot save because this file already exists:\n{target}",
                parent=self,
            )
            return False

        try:
            self.loaded_data.drop(columns="__cluster_sequential_number").to_csv(
                target, index=False
            )
        except PermissionError:
            messagebox.showwarning(
                message="This clerical sample is already open in another program. "
                "Please close that program.",
                parent=self,
            )
            return False

        # The new file is on disk, so record that before tidying up.
        self.saved_path = target
        self.saved_data = self.loaded_data.copy(deep=True)

        if previous != target:
            try:
                previous.unlink(missing_ok=True)
            except PermissionError:
                messagebox.showwarning(
                    message="Saved, but the old file could not be removed "
                    f"because it is open in another program:\n{previous}",
                    parent=self,
                )
        return True

    def _discard_session(self) -> None:
        """Give up on the current file without saving."""
        # A new file, or one that was already DONE, goes back to its
        # original name because nothing on disk has changed. Only a file
        # that was already in progress keeps its in-progress name.
        paths = self.loaded_paths
        was_done = paths.original.stem.endswith(DONE_SUFFIX)

        if self.saved_path is None and (not self.is_resumed or was_done):
            self._release_file(paths)

    def on_exit(self) -> None:
        """Ask whether to save the current session before quitting."""
        if self.data is None or self._ask_to_save():
            self.destroy()

    def _clear_session(self) -> None:
        """Unload the current file and show the empty window again."""
        self.paths = None
        self.data = None
        self.saved_data = None
        self.current_cluster = 0
        self.n_clusters = 0
        self.current_rows = []
        self.is_resumed = False
        self.saved_path = None
        self.show_hide_diff = False
        self.update_gui()


def main(config_path: str | Path = "config_clusters.ini") -> None:
    """Run the cluster version of crow."""
    config_path = Path(config_path)
    settings = CaseSensitiveConfigParser()
    error: str | None = None

    try:
        found = settings.read(config_path)
    except configparser.Error as exc:
        error = f"Could not read the configuration file:\n{exc}"
    else:
        if not found:
            error = f"Could not find the configuration file:\n{config_path.resolve()}"
        else:
            error = validate_config(settings)

    app = Crow(settings)

    if error:
        # Show the error once the window exists, so it has a parent.
        app.after_idle(app.abort_startup, error)
    app.mainloop()


if __name__ == "__main__":
    main()
