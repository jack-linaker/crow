"""The crow script for clustered data.

Before running the script, please edit the corresponding configuration
file.
"""

import configparser
import getpass
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import NamedTuple

import pandas as pd

IN_PROGRESS_SUFFIX = "_IN_PROGRESS"
DONE_SUFFIX = "_DONE"


class SessionPaths(NamedTuple):
    """The three files involved in one matching session."""

    original: Path
    working: Path
    completed: Path


def resolve_session_paths(chosen_path: str | Path, username: str) -> SessionPaths:
    """Work out the working and completed paths for a chosen file.

    No files are touched.

    Parameters
    ----------
    chosen_path
        The path to the CSV chosen by the user.
    username
        The username of the person running the app.

    Returns
    -------
    The original, working, and completed paths for the session.
    """
    original = Path(chosen_path)
    stem = original.stem

    for suffix in (IN_PROGRESS_SUFFIX, DONE_SUFFIX):
        if stem.endswith(suffix):
            # Resuming a previous session; add this user if it isn't
            # theirs.
            base_name = stem.removesuffix(suffix)
            if username not in base_name:
                base_name += f"_{username}"
            break
    else:
        base_name = f"{stem}_{username}"

    return SessionPaths(
        original=original,
        working=original.with_name(f"{base_name}{IN_PROGRESS_SUFFIX}{original.suffix}"),
        completed=original.with_name(f"{base_name}{DONE_SUFFIX}{original.suffix}"),
    )


def first_blank_index(df: pd.DataFrame, column: str) -> int | None:
    """Find the index of the first row where a column is blank.

    Parameters
    ----------
    df
        The data to search. Blank values must be empty strings.
    column
        The name of the column to check for blank values.

    Returns
    -------
    The index of the first row whose specified column is blank, or
    ``None`` if no row is blank.
    """
    blanks: list[int] = df.index[df[column] == ""].tolist()
    if len(blanks) == 0:
        return None
    return blanks[0]


class ClericalApp(tk.Tk):
    """A window and allows users to clerically review records.

    The app starts with no file loaded. A file is chosen from the File
    menu, which calls :meth:`open_file`.
    """

    def __init__(self, settings: configparser.ConfigParser) -> None:
        """Initialise the ClericalApp with no file loaded."""
        super().__init__()
        self.settings = settings

        # State that only exists once a file has been loaded.
        self.paths: SessionPaths | None = None
        self.data: pd.DataFrame | None = None
        self.current_cluster: int | None = None
        self.n_clusters = 0
        self.current_rows: list[int] = []
        self.is_resumed = False
        self.saved_path = None

        # Records ticked in the current cluster, as a comma-joined
        # string of record IDs, and rows in the cluster not yet given a
        # decision.
        self.selected_ids = ""
        self.undecided_rows: list[int] = []
        self.match_done: ttk.Label | None = None

        # Set the window title.
        self.title("Crow")

        # Create the menu bar.
        self.menu_bar = tk.Menu(self)
        self.config(menu=self.menu_bar)

        self.file_menu = tk.Menu(self.menu_bar, tearoff=False)
        self.menu_bar.add_cascade(label="File", menu=self.file_menu)
        self.file_menu.add_command(
            label="Open",
            command=self.open_file,
            accelerator="Ctrl+O",
        )
        self.file_menu.add_command(
            label="Save",
            command=self.save,
            accelerator="Ctrl+S",
            state="disabled",
        )
        self.file_menu.add_separator()
        self.file_menu.add_command(
            label="Quit",
            command=self.on_exit,
            accelerator="Alt+F4",
        )

        self.bind("<Control-o>", lambda event: self.open_file() or "break")
        self.bind("<Control-s>", lambda event: self.save() or "break")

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
        self.tool_frame.grid(
            row=0, column=0, columnspan=1, sticky="ew", padx=10, pady=10
        )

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
        self.button_frame.grid(row=2, column=0, columnspan=1, padx=10, pady=10)

        # Create a protocol for if user presses the 'X' (top right).
        self.protocol("WM_DELETE_WINDOW", self.on_exit)

        # Create the text size component.
        self.text_size = 10
        self.text_bold_boolean = 0
        self.text_bold = ""

        self.style = ttk.Style()
        self.style.configure(".", font=("Helvetica", f"{self.text_size}"))

        # SHOW/HIDE DIFFERENCES CLASS VARIABLES
        # Toggle on and off.
        self.show_hide_diff = False
        # A container to hold the names of all their tags.
        self.tags_container = {}
        # A dictionary containing column headers as keys and items of
        # the first row as values.
        self.comparison_values = {}
        # A list of all the columns that need comparing.
        self.columns_to_compare = []

        # The widgets for the records currently on screen, rebuilt on
        # every redraw. record_cells[v] maps a column name to the Text
        # widget for the v-th record in the cluster.
        self.record_cells: list[dict[str, tk.Text]] = []
        self.row_check_vars: list[tk.IntVar] = []
        self.row_checkbuttons: list[tk.Checkbutton] = []

        self.draw_tool_frame()
        self.draw_record_frame()
        self.draw_button_frame()

    @property
    def record_id_col(self) -> str:
        """The name of the column holding the unique record IDs."""
        return self.settings["record_id_col"]["record_id"]

    @property
    def comment_box_enabled(self) -> bool:
        """Whether the config asks for a comment box."""
        return bool(int(self.settings["custom_settings"]["comment_box"]))

    @property
    def is_finished(self) -> bool:
        """Whether a file is loaded and every cluster has been decided."""
        return self.data is not None and self.current_cluster >= self.n_clusters

    def report_callback_exception(self, exc, val, tb) -> None:
        """Show unhandled errors in a dialog."""
        messagebox.showerror("Unexpected error", f"{exc.__name__}: {val}", parent=self)

    def abort_startup(self, message: str) -> None:
        """Show a start-up error over the main window, then close."""
        messagebox.showerror("Cannot start crow", message, parent=self)
        self.destroy()

    def open_file(self) -> None:
        """Ask the user for a CSV and load it.

        If a file is already loaded, the user is first asked whether to
        save it.
        """
        if self.data is not None and not self._close_current_session():
            return

        chosen_path = filedialog.askopenfilename(
            parent=self, filetypes=[("CSV files", "*.csv")]
        )
        if chosen_path:
            self.load_file(chosen_path)

    def _close_current_session(self) -> bool:
        """Ask whether to save the loaded file, then unload it.

        Returns
        -------
        ``False`` if the user cancelled or the save failed, in which
        case the current file stays loaded.
        """
        should_save = messagebox.askyesnocancel(
            "Save current file?",
            "Do you want to save your progress before closing this session?",
            parent=self,
        )
        if should_save is None:
            return False

        if should_save:
            if not self._save():
                return False
        else:
            self._discard_session()

        self._clear_session()
        return True

    def load_file(self, chosen_path: str | Path) -> None:
        """Claim, read, validate, and display the chosen file."""
        paths = resolve_session_paths(chosen_path, getpass.getuser())

        # Renaming first claims the file for this user, and fails if the
        # file is open in another program.
        if paths.working != paths.original:
            try:
                paths.original.rename(paths.working)
            except (PermissionError, FileNotFoundError):
                self._show_file_in_use()
                return

        try:
            data = pd.read_csv(paths.working, dtype=str, keep_default_na=False)

            is_duplicate = data[self.record_id_col].duplicated()
            if is_duplicate.any():
                self._release_file(paths)
                messagebox.showerror(
                    "Duplicate record IDs",
                    "The record ID(s) "
                    f"{data.loc[is_duplicate, self.record_id_col].tolist()} are not "
                    "unique.",
                    parent=self,
                )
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
        cluster_var = self.settings["cluster_id_number"]["cluster_id"]
        data["cluster_sequential_number"] = pd.factorize(data[cluster_var])[0]

        self.data = data
        self.paths = paths
        self.is_resumed = is_resumed
        self.saved_path = None
        self.n_clusters = data["cluster_sequential_number"].nunique()

        # Start at the cluster of the first record without a match
        # decision, or past the last cluster if every record has one.
        first_blank = first_blank_index(data, "Match")
        if first_blank is None:
            self.current_cluster = self.n_clusters
        else:
            self.current_cluster = int(
                data.loc[first_blank, "cluster_sequential_number"]
            )
        self.current_rows = self._rows_in_cluster(self.current_cluster)

        self.selected_ids = ""
        self.undecided_rows.clear()
        self.tags_container = {}
        self.comparison_values = {}
        self.columns_to_compare = []
        self.show_hide_diff = False
        self.update_gui()

    def _rows_in_cluster(self, cluster: int) -> list[int]:
        """Get the row labels of the records in a cluster."""
        return self.data.index[
            self.data["cluster_sequential_number"] == cluster
        ].to_list()

    @staticmethod
    def _release_file(paths: SessionPaths) -> None:
        """Undo the in-progress rename."""
        if paths.working != paths.original and paths.working.exists():
            paths.working.rename(paths.original)

    def _show_file_in_use(self) -> None:
        """Tell the user the chosen file is open elsewhere."""
        messagebox.showerror(
            "File in use",
            "This clerical sample is open in another program. Please close it and try "
            "again.",
            parent=self,
        )

    def _on_record_frame_configure(self, event: tk.Event) -> None:
        """Ensure scrollregion is as tall as the canvas."""
        x1, y1, x2, y2 = self.canvas.bbox("all")
        canvas_height = self.canvas.winfo_height()
        bottom = max(y2, canvas_height)
        self.canvas.configure(scrollregion=(x1, y1, x2, bottom))

    def draw_tool_frame(self) -> None:
        """Draw the tool frame and widgets."""
        has_data = self.data is not None

        # Once matching is finished only Back remains usable.
        review_state = "normal" if has_data and not self.is_finished else "disabled"
        text_state = "disabled" if self.is_finished else "normal"

        # Configure the grid so the record counter can move to the right
        # of the tool frame.
        self.tool_frame.grid_columnconfigure(6, weight=1)

        self.highlighter_button = tk.Checkbutton(
            self.tool_frame,
            indicatoron=False,
            selectcolor="white",
            text="show/hide differences",
            font=f"Helvetica {self.text_size}",
            command=lambda: self.show_hide_differences(
                highlight_on=self.show_hide_diff
            ),
            height=1,
            state=review_state,
            width=20,
        )
        self.highlighter_button.grid(row=0, column=0, padx=10, pady=5, sticky="ns")
        # This button is rebuilt on every redraw, so make it look
        # pressed again if differences are currently being shown.
        if self.show_hide_diff:
            self.highlighter_button.select()

        self.separator_tf_1 = ttk.Separator(self.tool_frame, orient="vertical")
        self.separator_tf_1.grid(row=0, column=1, rowspan=1, pady=5, sticky="ns")

        self.text_smaller_button = tk.Button(
            self.tool_frame,
            font=f"Helvetica {self.text_size}",
            text="A-",
            height=1,
            width=3,
            command=lambda: self.change_text_size(0),
            state=text_state,
        )
        self.text_smaller_button.grid(
            row=0, column=2, padx=(10, 0), pady=5, sticky="ns"
        )

        self.text_bigger_button = tk.Button(
            self.tool_frame,
            font=f"Helvetica {self.text_size}",
            text="A+",
            height=1,
            width=3,
            command=lambda: self.change_text_size(1),
            state=text_state,
        )
        self.text_bigger_button.grid(row=0, column=3, padx=2, pady=5, sticky="ns")

        self.bold_button = tk.Button(
            self.tool_frame,
            text="B",
            font=f"Helvetica {self.text_size} bold",
            height=1,
            width=3,
            command=self.make_text_bold,
            state=text_state,
        )
        self.bold_button.grid(row=0, column=4, pady=5, sticky="ns")

        # Current cluster counter.
        if has_data:
            current = min(self.current_cluster + 1, self.n_clusters)
            count_msg = f"Cluster: {current} / {self.n_clusters}"
        else:
            count_msg = "Cluster: - / -"
        self.counter_matches = ttk.Label(
            self.tool_frame, text=count_msg, font=f"Helvetica {self.text_size}"
        )
        self.counter_matches.grid(row=0, column=6, padx=10, sticky="e")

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
                font=f"Helvetica {self.text_size}",
            ).grid(row=0, column=0, padx=20, pady=20)
            return

        num_match_cols = 0
        # Create column header labels and place all them on row 1,
        # column n + 1.
        for n, column_title in enumerate(
            self.settings.options("column_headers_and_order")
        ):
            # Remove spaces from the user input and split them into
            # different components.
            col_header = (
                self.settings["column_headers_and_order"][column_title]
                .replace(" ", "")
                .split(",")
            )

            header_label = ttk.Label(
                self.record_frame,
                text=col_header[0],
                font=f"Helvetica {self.text_size} bold",
            )
            header_label.grid(
                row=1, column=n + 1, columnspan=1, sticky="w", padx=10, pady=3
            )
            num_match_cols += 1

        # Iterate over column info and order.
        for n, column_file_title in enumerate(
            self.settings.options("column_file_info_and_order")
        ):
            row_num = 3
            sep_row = 4

            # Create a style for header separator.
            style = ttk.Style()
            style.configure("grey.TSeparator", background="Wheat4")
            header_separator = ttk.Separator(
                self.record_frame, orient="horizontal", style="grey.TSeparator"
            )
            if self.text_size != 10:
                text_size_multiplier = 1 + ((self.text_size - 10) / 10)
            elif self.text_size == 10:
                text_size_multiplier = 1

            # Grid separator.
            header_separator.grid(
                row=2,
                column=0,
                columnspan=num_match_cols + 1,
                sticky="ns",
                ipadx=80 * (num_match_cols + 1) * text_size_multiplier,
                ipady=1,
            )

            for v, row_label in enumerate(self.current_rows):
                col_header = (
                    self.settings["column_file_info_and_order"][column_file_title]
                    .replace(" ", "")
                    .split(",")
                )

                # Create a text label.
                exec(
                    f'self.{col_header[0]}row{v} = tk.Text(self.record_frame, height=1, relief="flat", bg="gray93")'
                )

                # Enter in the text from the df.
                exec(
                    f'self.{col_header[0]}row{v}.insert("1.0", self.data["{col_header[0]}"][{row_label}])'
                )

                # Configure Text so that it is a specified width, font
                # and cannot be interacted with.
                exec(
                    f'self.{col_header[0]}row{v}.config(width=len(self.data["{col_header[0]}"][{row_label}]) + 10, font=f"Helvetica {self.text_size} {self.text_bold}", state="disabled")'
                )

                # Grid the text label to the widget.
                exec(
                    f'self.{col_header[0]}row{v}.grid(row={row_num}, column={n + 1}, columnspan=1, padx=10, pady=3, sticky="w")'
                )

                # Create a checkbutton and append it to the list of
                # checkbutton variables.
                exec(f"self.check_{v} = tk.IntVar()")
                exec(
                    f"self.checkbutton{v} = tk.Checkbutton(self.record_frame, variable=self.check_{v})"
                )
                exec(f"self.checkbutton{v}.deselect()")
                exec(f"self.checkbutton{v}.grid(row={row_num}, column=0)")

                row_separator = ttk.Separator(self.record_frame, orient="horizontal")
                row_separator.grid(
                    row=sep_row,
                    column=0,
                    columnspan=num_match_cols + 1,
                    sticky="ns",
                    ipadx=80 * (num_match_cols + 1) * text_size_multiplier,
                    ipady=1,
                )

                if col_header[0] not in self.columns_to_compare:
                    self.columns_to_compare.append(col_header[0])

                if self.data.loc[row_label, "Match"] == "":
                    exec(f'self.checkbutton{v}.config(state="normal")')
                else:
                    exec(f'self.checkbutton{v}.config(state="disabled")')

                row_num += 2
                sep_row += 2

    def draw_button_frame(self) -> None:
        """Draw the button frame and widgets."""
        has_data = self.data is not None
        state = "normal" if has_data else "disabled"
        decide_state = "normal" if has_data and not self.is_finished else "disabled"

        self.match_button = tk.Button(
            self.button_frame,
            text="Match",
            font=f"Helvetica {self.text_size}",
            command=lambda: self.update_index(is_match=True),
            bg="DarkSeaGreen1",
            state=decide_state,
        )
        self.match_button.grid(row=0, column=0, columnspan=1, padx=15, pady=10)
        self.non_match_button = tk.Button(
            self.button_frame,
            text="No more matches",
            font=f"Helvetica {self.text_size}",
            command=lambda: self.update_index(is_match=False),
            bg="light salmon",
            state=decide_state,
        )
        self.non_match_button.grid(row=0, column=1, columnspan=1, padx=15, pady=10)

        self.back_button = tk.Button(
            self.button_frame,
            text="Back",
            font=f"Helvetica {self.text_size}",
            command=self.go_back,
            state=state,
        )
        self.back_button.grid(row=0, column=2, columnspan=1, padx=15, pady=10)

        self.select_all_button = tk.Button(
            self.button_frame,
            text="Select All",
            font=f"Helvetica {self.text_size}",
            command=self.select_all_checkboxes,
            bg="LightBlue1",
            state=decide_state,
        )
        self.select_all_button.grid(row=0, column=3, padx=15, pady=10)

        if not has_data:
            return

        # Disable back button if no previous clusters exist.
        if self.current_cluster == 0 and self.current_num_cluster_decisions() == 0:
            self.back_button.config(state="disabled")

        # Add in the comment widget based on config option.
        if self.comment_box_enabled:
            # Create comments column if one does not exist.
            if "Comments" not in self.data:
                self.data["Comments"] = ""

            # Get the position info from button 1.
            info_button = self.match_button.grid_info()

            self.comment_label = ttk.Label(
                self.button_frame,
                text="Comment:",
                font=f"Helvetica {self.text_size} bold",
            )
            self.comment_label.grid(
                row=info_button["row"] + 1, column=0, columnspan=1, sticky="e"
            )

            self.comment_entry = ttk.Combobox(self.button_frame, state=decide_state)
            self.comment_entry.grid(
                row=info_button["row"] + 1,
                column=1,
                columnspan=3,
                sticky="sew",
                padx=5,
                pady=5,
            )

            comment_values = self.settings["custom_settings"]["comment_values"]
            if comment_values:
                self.comment_entry["values"] = comment_values.split(",")

    def update_gui(self) -> None:
        """Update the GUI labels based on the records."""
        self.file_menu.entryconfig(
            "Save", state="normal" if self.data is not None else "disabled"
        )
        for widget in self.button_frame.winfo_children():
            widget.destroy()
        for widget in self.record_frame.winfo_children():
            widget.destroy()
        for widget in self.tool_frame.winfo_children():
            widget.destroy()

        self.draw_tool_frame()
        self.draw_record_frame()
        self.draw_button_frame()
        self._update_finished_label()

        if self.data is not None:
            # Clear comment box entry.
            if self.comment_box_enabled:
                self.comment_entry.delete(0, "end")

            # Disable back button if no previous clusters exist.
            if self.current_cluster == 0 and self.current_num_cluster_decisions() == 0:
                self.back_button.config(state="disabled")
            else:
                self.back_button.config(state="normal")

        self.tags_container = {}
        self.comparison_values = {}

        # Re-apply the highlighting to the new records if it is switched
        # on. There is nothing to highlight once matching is finished.
        if self.show_hide_diff and self.current_rows:
            self.show_hide_differences(highlight_on=False)

    def make_text_bold(self) -> None:
        """Toggle text boldness."""
        if not self.text_bold_boolean:
            self.text_bold_boolean = 1
            self.text_bold = "bold"
        else:
            self.text_bold_boolean = 0
            self.text_bold = ""

        self.update_gui()

    def change_text_size(self, size_change) -> None:
        """Change the size of the text.

        Parameters
        ----------
        size_change : int - boolean
            By how much should the text size change?
        """
        # Depending on the argument passed - increase/decrease text
        # size/geometry parameters.
        if size_change:
            self.text_size += 1
        else:
            self.text_size -= 1

        self.update_gui()

    def get_matches(self) -> None:
        """Create a string of the record IDs ticked in the current cluster."""
        # Add to the list of matches; the index of any that are selected
        # by the checkbox.
        ticked_rows = []
        for v, row_label in enumerate(self.current_rows):
            if getattr(self, f"check_{v}").get():
                ticked_rows.append(row_label)

        # Creates a string that is the record IDs that match; separated
        # by a comma.
        for row_label in ticked_rows:
            self.selected_ids += str(self.data[self.record_id_col][row_label]) + ","

    def current_num_cluster_decisions(self):
        """Get the number of matches in the current cluster.

        Returns
        -------
        int
            The number of records in the currently selected cluster that
            have been marked as a match.
        """
        # Counting records as a match if there is something in their
        # corresponding match column.
        return sum(self.data.loc[i, "Match"] != "" for i in self.current_rows)

    def update_df(self, *, is_match: bool) -> None:
        """Update the DataFrame with the matching outcome.

        Parameters
        ----------
        is_match
            ``True`` if the match button was pressed, ``False`` if the
            no more matches button was pressed.
        """
        # Create a list of checkboxes ticked by the user.
        checkboxes_selected = self.selected_ids.split(",")

        if is_match:
            # For each record in the current cluster.
            for i in self.current_rows:
                # If 1 or 0 records are selected, present user with
                # warning.
                if len(checkboxes_selected) <= 2:
                    messagebox.showwarning(
                        message="Two or more records must be selected to make a match",
                        parent=self,
                    )
                    break

                # Otherwise if the match column is currently empty.
                if self.data.loc[i, "Match"] == "":
                    # If a record is selected by checkbutton.
                    if self.data[self.record_id_col][i] in self.selected_ids:
                        # Append currently selected records' record IDs
                        # to the match column.
                        self.data.loc[i, "Match"] = self.selected_ids

                        # Remove matched records in cluster from list of
                        # those not yet matched.
                        try:
                            self.undecided_rows.remove(i)

                        # For cases where matched records have already
                        # been removed (big clusters).
                        except ValueError:
                            pass

                        # If comment box specified in config.
                        if self.comment_box_enabled:
                            # For each row where checkbox selected,
                            # append the comment box contents.
                            self.data.loc[i, "Comments"] = self.comment_entry.get()

                    # Append those not selected by checkbutton to list
                    # of those not yet matched.
                    else:
                        self.undecided_rows.append(i)

            # If there are 1 or 0 records remaining without matching
            # decisions.
            if (len(self.current_rows) - self.current_num_cluster_decisions()) <= 1:
                # For this remaining record, mark as a non-match.
                for i in self.undecided_rows:
                    self.data.loc[i, "Match"] = "No match in cluster"
        else:
            # Mark each record in cluster that has a null match decision
            # as a non-match.
            for i in self.current_rows:
                if self.data.loc[i, "Match"] == "":
                    self.data.loc[i, "Match"] = "No match in cluster"

                    # If comment box specified in config.
                    if self.comment_box_enabled:
                        self.data.loc[i, "Comments"] = self.comment_entry.get()

    def update_index(self, *, is_match: bool) -> None:
        """Record the decision, then move on to the next cluster if done.

        Parameters
        ----------
        is_match
            ``True`` if the match button was pressed, ``False`` if the
            no more matches button was pressed.
        """
        # Update the list of matching record IDs.
        self.get_matches()

        # Update the underlying DataFrame with matching record IDs.
        self.update_df(is_match=is_match)

        self.update_gui()

        # Reset match string so different pairings can be made in that
        # cluster.
        self.selected_ids = ""

        # Clear the list of records in cluster remaining unmatched.
        self.undecided_rows.clear()

        # If match button has been clicked and there are still unmatched
        # records in cluster, stay on this cluster
        cluster_has_undecided = (
            len(self.current_rows) > self.current_num_cluster_decisions()
        )
        if is_match and cluster_has_undecided:
            return

        # Otherwise no more matches can be made in this cluster, so move
        # to the next one. If that was the last cluster, the redraw also
        # puts everything in its finished state.
        self.current_cluster += 1
        self.current_rows = self._rows_in_cluster(self.current_cluster)
        self.tags_container = {}
        self.update_gui()

    def _update_finished_label(self) -> None:
        """Show the finished message only while there is nothing left to decide."""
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
            self.match_done.grid(row=1, column=0, columnspan=1)

    def go_back(self) -> None:
        """Go back to the previous cluster."""
        # Update current_cluster IF there are no decisions in current
        # cluster.
        if self.current_num_cluster_decisions() == 0:
            self.current_cluster -= 1
            self.current_rows = self._rows_in_cluster(self.current_cluster)

        # Reset new (previous record) to empty strings.
        for i in self.current_rows:
            self.data.loc[i, "Match"] = ""
            self.data.loc[i, "Comments"] = ""

        # Clean the selection.
        self.selected_ids = ""

        # Clear list of not matched yet.
        self.undecided_rows.clear()

        # Redrawing also re-enables the match buttons and removes the
        # finished message when stepping back out of the finished state.
        self.update_gui()

    def select_all_checkboxes(self) -> None:
        """Tick every enabled row checkbox for the current cluster.

        Disabled checkboxes (rows where "Match" value is already
        populated) are left unchanged.
        """
        for i in range(len(self.current_rows)):
            checkbutton = getattr(self, f"checkbutton{i}")
            if str(checkbutton.cget("state")) == "normal":
                checkbutton.select()

    def show_hide_differences(self, *, highlight_on: bool) -> None:
        """Toggle highlight of record value differences.

        Parameters
        ----------
        highlight_on
            Whether differences are currently highlighted. If not, they
            are highlighted; if so, the highlighting is removed.
        """
        if not highlight_on:
            # Next time this function is called it will remove tags.
            self.show_hide_diff = True

            # For the first row in the cluster: for each column to
            # compare; add col and value to self.comparison_values
            for col in self.columns_to_compare:
                self.comparison_values[col] = self.data.loc[self.current_rows[0], col]

                # Create a dictionary for the current comparison.
                current_comparison = {}

                # For each comparison row.
                for n, current_comparison_row in enumerate(self.current_rows[1:]):
                    # Create column: value pair.
                    current_comparison[col] = self.data.loc[current_comparison_row, col]
                    # For the values in data rows that need to be
                    # highlighted.

                    # Some empty variables to control the flow of the
                    # difference indicator: a list of list to hold start
                    # and end of difference value:
                    char_consistent = []

                    # A list of the start and end value of differences
                    # for the current iteration:
                    container = []
                    string_start = 1
                    string_end = 0
                    count = 0

                    # Zip comparison values and current comparison and
                    # compare each zipped item.
                    for char_comparison, char_highlight in zip(
                        self.comparison_values[col], current_comparison[col]
                    ):
                        # If the comparison char is not the same as the
                        # highlighter char.
                        if char_comparison != char_highlight:
                            # If this is the first diff append count to
                            # container.
                            if string_start:
                                # Start the container values.
                                container.append(count)

                                string_start = 0

                            # If we are at the end of string comparison.
                            if (
                                count
                                == min(
                                    len(self.comparison_values[col]),
                                    len(current_comparison[col]),
                                )
                                - 1
                            ):
                                container.append(count + 1)
                                # Pass this start and end values to the
                                # overall container.
                                char_consistent.append(container)
                        elif char_comparison == char_highlight:
                            if string_end == string_start:
                                # Add it to the container to complete
                                # the char number differences.
                                container.append(count)

                                # Restart this variable.
                                string_start = 1

                                # Pass this start and end values to the
                                # overall container.
                                char_consistent.append(container)

                                container = []
                        # Increase the count.
                        count += 1

                    # For each tag # in char consistent create the tag
                    # and save the tag name.
                    for tag_adder in range(len(char_consistent)):
                        if col in self.tags_container:
                            temp_val = f"{col}_diff{str(tag_adder)}"
                            if temp_val not in self.tags_container[col]:
                                self.tags_container[col].append(
                                    f"{col}_diff{str(tag_adder)}"
                                )
                        else:
                            self.tags_container[col] = [f"{col}_diff{str(tag_adder)}"]

                        exec(
                            f'self.{col}row{n + 1}.tag_add(f"{col}_diff{str(tag_adder)}", f"1.{char_consistent[tag_adder][0]}", f"1.{char_consistent[tag_adder][-1]}")'
                        )

                        exec(
                            f'self.{col}row{n + 1}.tag_config(f"{col}_diff{str(tag_adder)}", background="yellow", foreground="black")'
                        )
        else:
            # For all variable labels with differences - remove the tag
            # labels.
            for n in range(0, len(self.current_rows) - 1):
                for col, value in self.tags_container.items():
                    for item in value:
                        exec(f'self.{col}row{n + 1}.tag_remove("{item}", "1.0", "end")')

            self.show_hide_diff = False

    def save(self) -> None:
        """Save the current progress without closing the application."""
        if self.data is not None:
            self._save()

    def _save(self) -> bool:
        """Write the current progress to disk.

        Returns
        -------
        ``False`` if the file could not be written because it is open in
        another program.
        """
        target = self.paths.completed if self.is_finished else self.paths.working
        previous = (
            self.saved_path if self.saved_path is not None else self.paths.working
        )
        try:
            self.data.to_csv(target, index=False)
            if previous != target:
                previous.unlink(missing_ok=True)
        except PermissionError:
            messagebox.showwarning(
                message="This clerical sample is already open in another program. "
                "Please close that program.",
                parent=self,
            )
            return False
        self.saved_path = target
        return True

    def _discard_session(self) -> None:
        """Give up on the current file without saving."""
        # A new file, or one that was already DONE, goes back to its
        # original name because nothing on disk has changed. Only a file
        # that was already in progress keeps its in-progress name.
        was_done = self.paths.original.stem.endswith(DONE_SUFFIX)
        if self.saved_path is None and (not self.is_resumed or was_done):
            self._release_file(self.paths)

    def on_exit(self) -> None:
        """Ask whether to save the current session before quitting."""
        if self.data is None or self._close_current_session():
            self.destroy()

    def _clear_session(self) -> None:
        """Unload the current file and show the empty window again."""
        self.paths = None
        self.data = None
        self.current_cluster = None
        self.n_clusters = 0
        self.current_rows = []
        self.is_resumed = False
        self.saved_path = None

        self.selected_ids = ""
        self.undecided_rows.clear()
        self.tags_container = {}
        self.comparison_values = {}
        self.columns_to_compare = []
        self.show_hide_diff = False

        self.update_gui()


def main(config_path: str | Path = "config_clusters.ini") -> None:
    """Run the cluster version of crow."""
    config_path = Path(config_path)
    settings = configparser.ConfigParser()
    found = settings.read(config_path)

    app = ClericalApp(settings)
    if not found:
        # Show the error once the window exists, so it has a parent.
        app.after_idle(
            app.abort_startup,
            f"Could not find the configuration file:\n{config_path.resolve()}",
        )
    app.mainloop()


if __name__ == "__main__":
    main()
