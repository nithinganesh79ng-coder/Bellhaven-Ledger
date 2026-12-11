"""Stable ipywidgets review UI. Launch via Review.ipynb (local Jupyter or Colab).
Default read-only CRM mode. Review decisions may still be recorded in SQLite.
"""
import io
import json
import sqlite3
import os
from pathlib import Path
from html import escape
from contextlib import closing, redirect_stdout, redirect_stderr
from functools import partial
import ipywidgets as widgets
from IPython.display import display
import bellhaven_daily_sync as daily
from bellhaven_executor import execute_reviewed

DB_PATH = None
LIVE_WRITES_ENABLED = False

def configure(db_path, token=None, *, enable_writes=False):
    global DB_PATH, LIVE_WRITES_ENABLED, get_review_queue, load_proposal, get_operation_log, get_audit_history, record_decision, execute_approved_proposal
    DB_PATH = Path(db_path).expanduser().resolve()
    if not DB_PATH.is_file():
        raise FileNotFoundError('Restore or initialize the persistent ledger first.')
    if enable_writes and not token:
        raise ValueError('Token required for live execution.')
    LIVE_WRITES_ENABLED = bool(enable_writes)
    get_review_queue = partial(daily.get_review_queue, db_path=DB_PATH)
    load_proposal = partial(daily.load_proposal, db_path=DB_PATH)
    get_operation_log = partial(daily.get_operation_log, db_path=DB_PATH)
    get_audit_history = partial(daily.get_audit_history, db_path=DB_PATH)
    record_decision = partial(daily.record_decision, db_path=DB_PATH)
    def execute_approved_proposal(proposal_id):
        if not LIVE_WRITES_ENABLED:
            raise PermissionError('Live execution disabled.')
        return execute_reviewed(proposal_id, token, DB_PATH, authorized=True)
    return launch_review_app()

def download_ledger_backup():
    backup = DB_PATH.with_name(DB_PATH.stem + '_backup.sqlite3')
    with closing(sqlite3.connect(DB_PATH)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
        if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('Backup integrity failed.')
    os.chmod(backup,0o600)
    try:
        from google.colab import files
    except ImportError:
        return backup
    files.download(str(backup))
    return backup


def safe_text(value):

    return escape(str(value if value is not None else ""))

def format_json(value):

    return safe_text(
        json.dumps(
            value,
            indent=2,
            ensure_ascii=False,
            default=str
        )
    )

def html_panel(title, content):

    return f"""
    <div style="
        border:1px solid #cbd5e1;
        border-radius:8px;
        padding:16px;
        margin:10px 0;
        background:#ffffff;
        color:#172033;
    ">
        <h3 style="margin-top:0;">
            {safe_text(title)}
        </h3>
        {content}
    </div>
    """

def format_pre(value):

    return f"""
    <pre style="
        white-space:pre-wrap;
        overflow-wrap:anywhere;
        background:#f1f5f9;
        color:#172033;
        padding:12px;
        border-radius:6px;
        font-size:12px;
    ">{format_json(value)}</pre>
    """

def metric_card(label, value):

    return f"""
    <div style="
        flex:1;
        min-width:120px;
        background:#f8fafc;
        border:1px solid #cbd5e1;
        border-radius:8px;
        padding:14px;
        color:#172033;
    ">
        <div style="font-size:12px;color:#475569;">
            {safe_text(label)}
        </div>

        <div style="font-size:26px;font-weight:700;">
            {safe_text(value)}
        </div>
    </div>
    """

def launch_review_app():

    # Application controls

    header = widgets.HTML(
        value="""
        <div style="
            background:#14263d;
            color:white;
            border-radius:10px;
            padding:24px;
            margin-bottom:12px;
        ">
            <div style="font-size:12px;letter-spacing:2px;">
                CRM OWNERSHIP RECONCILIATION
            </div>

            <h1 style="margin:8px 0;color:white;">
                Bellhaven Ledger
            </h1>

            <div style="color:#cbd5e1;">
                Evidence-driven facility matching,
                financial governance and human review.
            </div>
        </div>
        """
    )

    dashboard = widgets.HTML()

    mode_banner = widgets.HTML()

    filter_dropdown = widgets.Dropdown(
        options=[
            ("All history", "ALL"),
            ("Current proposals", "CURRENT"),
            ("Pending review", "PENDING"),
            ("Approved", "APPROVED"),
            ("Rejected", "REJECTED"),
            ("Successfully executed", "SUCCEEDED"),
            ("Execution exceptions", "EXCEPTIONS")
        ],
        value="ALL",
        description="Filter:",
        layout=widgets.Layout(width="100%")
    )

    proposal_dropdown = widgets.Dropdown(
        options=[],
        description="Proposal:",
        layout=widgets.Layout(width="100%"),
        style={"description_width": "initial"}
    )

    proposal_detail = widgets.HTML()

    evidence_detail = widgets.HTML()

    operations_detail = widgets.HTML()

    reviewer = widgets.Text(
        value="",
        description="Reviewer:",
        placeholder="Enter reviewer name",
        layout=widgets.Layout(width="100%")
    )

    reason = widgets.Textarea(
        value="",
        description="Reason:",
        placeholder="Document your decision and supporting evidence.",
        layout=widgets.Layout(
            width="100%",
            height="100px"
        )
    )

    confirm_review = widgets.Checkbox(
        value=False,
        description="I reviewed the evidence and proposed changes.",
        indent=False,
        layout=widgets.Layout(width="100%")
    )

    confirm_execution = widgets.Checkbox(
        value=False,
        description="I explicitly authorize the approved CRM writes.",
        indent=False,
        layout=widgets.Layout(width="100%")
    )

    approve_button = widgets.Button(
        description="Approve Proposal",
        button_style="success",
        icon="check",
        layout=widgets.Layout(
            width="190px",
            height="42px"
        )
    )

    reject_button = widgets.Button(
        description="Reject Proposal",
        button_style="danger",
        icon="times",
        layout=widgets.Layout(
            width="190px",
            height="42px"
        )
    )

    execute_button = widgets.Button(
        description="Execute Approved",
        button_style="warning",
        icon="play",
        layout=widgets.Layout(
            width="190px",
            height="42px"
        )
    )

    refresh_button = widgets.Button(
        description="Refresh Queue",
        icon="refresh",
        layout=widgets.Layout(width="190px")
    )

    backup_button = widgets.Button(
        description="Save Backup",
        icon="download",
        layout=widgets.Layout(width="190px")
    )

    status_message = widgets.HTML()

    journal_output = widgets.HTML()

    audit_output = widgets.HTML()

    state = {
        "busy": False,
        "refreshing": False
    }


    # --------------------------------------------------------
    # Dashboard Rendering
    # --------------------------------------------------------

    def update_dashboard():

        queue = get_review_queue()

        current = queue[
            queue["is_current"] == 1
        ]

        metrics = [
            ("Current proposals", len(current)),
            ("Historical records", len(queue)),
            (
                "Pending",
                current["decision_status"].eq("PENDING").sum()
            ),
            (
                "Approved",
                current["decision_status"].eq("APPROVED").sum()
            ),
            (
                "Rejected",
                current["decision_status"].eq("REJECTED").sum()
            ),
            (
                "Executed (all history)",
                queue["execution_status"].eq("SUCCEEDED").sum()
            ),
            (
                "Exceptions (all history)",
                queue["execution_status"].isin([
                    "FAILED",
                    "PARTIAL",
                    "UNCERTAIN",
                    "IN_PROGRESS"
                ]).sum()
            )
        ]

        dashboard.value = (
            '<div style="display:flex;flex-wrap:wrap;gap:8px;">'
            + "".join(
                metric_card(label, value)
                for label, value in metrics
            )
            + "</div>"
        )

        if LIVE_WRITES_ENABLED:

            mode_banner.value = html_panel(
                "LIVE EXECUTION ENABLED",
                "Only explicitly approved and authorized "
                "proposals may execute."
            )

        else:

            mode_banner.value = html_panel(
                "REVIEW MODE - LIVE WRITES DISABLED",
                "The application is connected to the decision "
                "ledger. CRM execution remains disabled."
            )


    # --------------------------------------------------------
    # Proposal Rendering
    # --------------------------------------------------------

    def render_selected_proposal(change=None):

        proposal_id = proposal_dropdown.value

        confirm_review.value = False
        confirm_execution.value = False
        reason.value = ""

        if not proposal_id:

            proposal_detail.value = html_panel(
                "No proposals",
                "No proposals match the selected filter."
            )

            evidence_detail.value = ""
            operations_detail.value = ""

            approve_button.disabled = True
            reject_button.disabled = True
            execute_button.disabled = True

            journal_output.value = ""
            audit_output.value = ""

            return

        record = load_proposal(proposal_id)

        proposal = record["proposal"]

        review_notice = ""

        if proposal["manual_review"]:

            review_notice = """
            <p style="color:#92400e;font-weight:bold;">
                Explicit reviewer judgment required.
            </p>
            """

        proposal_detail.value = html_panel(
            proposal["subject"],
            f"""
            <p>
                <b>Action:</b>
                {safe_text(proposal["action"])}
            </p>

            <p>
                <b>Confidence:</b>
                {safe_text(proposal["confidence"])}
            </p>

            <p>
                <b>Decision:</b>
                {safe_text(record["decision_status"])}
            </p>

            <p>
                <b>Execution:</b>
                {safe_text(record["execution_status"])}
            </p>

            <p>
                <b>Proposal ID:</b>
                {safe_text(proposal_id)}
            </p>

            <p>
                <b>Reason:</b>
                {safe_text(proposal["reason"])}
            </p>

            {review_notice}

            <p>
                <b>Recorded reviewer:</b>
                {safe_text(record["reviewed_by"])}
            </p>

            <p>
                <b>Recorded decision reason:</b>
                {safe_text(record["decision_reason"])}
            </p>
            """
        )

        evidence = proposal["evidence"]

        evidence_detail.value = html_panel(
            "Supporting Evidence",
            format_pre(evidence)
        )

        operation_html = ""

        for index, operation in enumerate(
            proposal["operations"],
            start=1
        ):

            operation_html += f"""
            <h4>
                Operation {index} -
                {safe_text(operation["method"])}
            </h4>

            <p>
                <b>Target account:</b>
                {safe_text(
                    operation["account_id"]
                    or "New account"
                )}
            </p>

            <b>Before:</b>
            {format_pre(operation["before"])}

            <b>Proposed changes:</b>
            {format_pre(operation["payload"])}
            <hr>
            """

        if not operation_html:

            operation_html = (
                "<p>Investigation-only proposal. "
                "No API write requested.</p>"
            )

        operations_detail.value = html_panel(
            "Before / After - Proposed API Operations",
            operation_html
        )

        pending = (
            record["decision_status"] == "PENDING"
            and record["execution_status"] == "NOT_EXECUTED"
            and bool(record["is_current"])
        )

        executable = (
            record["decision_status"] == "APPROVED"
            and record["execution_status"] == "NOT_EXECUTED"
            and bool(record["is_current"])
            and LIVE_WRITES_ENABLED
        )

        approve_button.disabled = not pending

        reject_button.disabled = not pending

        execute_button.disabled = not executable


        journal = get_operation_log(proposal_id)

        if journal.empty:

            journal_output.value = (
                "<p>No API operations for this proposal.</p>"
            )

        else:

            columns = [
                "operation_index",
                "method",
                "target_account_id",
                "operation_status",
                "response_status",
                "result_account_id",
                "error_message"
            ]

            journal_output.value = (
                '<div style="overflow-x:auto;">'
                + journal[columns].to_html(
                    index=False,
                    escape=True
                )
                + "</div>"
            )

        audit = get_audit_history()

        selected_events = audit[
            audit["proposal_id"] == proposal_id
        ]

        audit_columns = [
            "event_type",
            "actor",
            "event_at",
            "event_details"
        ]

        audit_output.value = (
            '<div style="overflow-x:auto;">'
            + selected_events[audit_columns].to_html(
                index=False,
                escape=True
            )
            + "</div>"
        )


    def refresh_queue(change=None):

        if state["refreshing"]:
            return

        state["refreshing"] = True

        try:

            previous_id = proposal_dropdown.value

            queue = get_review_queue()

            if filter_dropdown.value in {"CURRENT", "PENDING"}:
                queue = queue[queue["is_current"] == 1].copy()

            selected_filter = filter_dropdown.value

            if selected_filter in {
                "PENDING",
                "APPROVED",
                "REJECTED"
            }:

                queue = queue[
                    queue["decision_status"] == selected_filter
                ]

            elif selected_filter == "SUCCEEDED":

                queue = queue[
                    queue["execution_status"] == "SUCCEEDED"
                ]

            elif selected_filter == "EXCEPTIONS":

                queue = queue[
                    queue["execution_status"].isin([
                        "FAILED",
                        "PARTIAL",
                        "UNCERTAIN",
                        "IN_PROGRESS"
                    ])
                ]

            options = []

            for row in queue.to_dict(orient="records"):

                label = (
                    f"{row['subject']} | "
                    f"{row['action']} | "
                    f"{row['decision_status']}"
                )

                options.append(
                    (label, row["proposal_id"])
                )

            proposal_dropdown.options = options

            available_ids = {
                value for label, value in options
            }

            if previous_id in available_ids:

                proposal_dropdown.value = previous_id

            elif options:

                proposal_dropdown.value = options[0][1]

            update_dashboard()

            render_selected_proposal()

        finally:

            state["refreshing"] = False


    # --------------------------------------------------------
    # Status Messages
    # --------------------------------------------------------

    def show_status(message, error=False):

        color = "#991b1b" if error else "#166534"

        background = "#fef2f2" if error else "#f0fdf4"

        status_message.value = f"""
        <div style="
            background:{background};
            color:{color};
            border:1px solid {color};
            border-radius:8px;
            padding:12px;
            margin:8px 0;
        ">
            {safe_text(message)}
        </div>
        """


    # --------------------------------------------------------
    # Human Decision Callbacks
    # --------------------------------------------------------

    def submit_decision(decision):

        if state["busy"]:
            return

        state["busy"] = True

        try:

            proposal_id = proposal_dropdown.value

            if not proposal_id:
                raise ValueError("Select a proposal.")

            if not confirm_review.value:
                raise ValueError(
                    "Confirm that you reviewed the evidence."
                )

            if not reviewer.value.strip():
                raise ValueError("Enter your reviewer name.")

            if not reason.value.strip():
                raise ValueError("Enter a decision reason.")

            record_decision(
                proposal_id=proposal_id,
                decision=decision,
                reviewer=reviewer.value,
                reason=reason.value
            )

            refresh_queue()

            show_status(
                f"Proposal {decision}. "
                "Decision recorded in SQLite. "
                "No CRM write executed."
            )

        except Exception as error:

            show_status(str(error), error=True)

        finally:

            state["busy"] = False


    def approve_callback(button):

        submit_decision("APPROVED")


    def reject_callback(button):

        submit_decision("REJECTED")


    # --------------------------------------------------------
    # Approved Execution Callback
    # --------------------------------------------------------

    def execute_callback(button):

        if state["busy"]:
            return

        state["busy"] = True

        try:

            if not LIVE_WRITES_ENABLED:
                raise PermissionError(
                    "Live execution is disabled."
                )

            if not confirm_execution.value:
                raise PermissionError(
                    "Explicit execution authorization required."
                )

            proposal_id = proposal_dropdown.value

            if not proposal_id:
                raise ValueError("Select a proposal.")

            record = load_proposal(proposal_id)

            if record["decision_status"] != "APPROVED":
                raise PermissionError(
                    "Proposal must be approved first."
                )

            execute_button.disabled = True

            approve_button.disabled = True

            reject_button.disabled = True

            show_status(
                "Execution initiated. "
                "Validating current evidence and CRM state."
            )

            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = execute_approved_proposal(proposal_id)

            refresh_queue()

            if result["status"] in {
                "SUCCEEDED",
                "NO_WRITE"
            }:

                show_status(
                    f"Execution status: {result['status']}. "
                    f"Verified operations: "
                    f"{result['verified_operations']}."
                )

            else:

                show_status(
                    f"Execution status: {result['status']}. "
                    f"{result.get('error', '')}",
                    error=True
                )

        except Exception as error:

            show_status(str(error), error=True)

        finally:

            state["busy"] = False


    def backup_callback(button):

        try:

            download_ledger_backup()

            show_status(
                "SQLite backup saved beside the working ledger."
            )

        except Exception as error:

            show_status(str(error), error=True)


    # --------------------------------------------------------
    # Connect Application Events
    # --------------------------------------------------------

    filter_dropdown.observe(
        refresh_queue,
        names="value"
    )

    proposal_dropdown.observe(
        render_selected_proposal,
        names="value"
    )

    approve_button.on_click(approve_callback)

    reject_button.on_click(reject_callback)

    execute_button.on_click(execute_callback)

    refresh_button.on_click(refresh_queue)

    backup_button.on_click(backup_callback)


    # --------------------------------------------------------
    # Application Layout
    # --------------------------------------------------------

    evidence_accordion = widgets.Accordion(
        children=[
            evidence_detail,
            operations_detail,
            journal_output,
            audit_output
        ]
    )

    evidence_accordion.set_title(
        0, "Supporting Evidence"
    )

    evidence_accordion.set_title(
        1, "Proposed API Changes"
    )

    evidence_accordion.set_title(
        2, "Execution Journal"
    )

    evidence_accordion.set_title(
        3, "Audit History"
    )

    evidence_accordion.selected_index = 1

    application = widgets.VBox([
        header,
        dashboard,
        mode_banner,
        filter_dropdown,
        proposal_dropdown,
        proposal_detail,
        evidence_accordion,
        widgets.HTML(
            "<h3>Human Review Decision</h3>"
        ),
        reviewer,
        reason,
        confirm_review,
        widgets.HBox([
            approve_button,
            reject_button
        ]),
        widgets.HTML(
            "<h3>Approved Execution</h3>"
        ),
        confirm_execution,
        execute_button,
        widgets.HBox([
            refresh_button,
            backup_button
        ]),
        status_message
    ])

    refresh_queue()

    return {
        "application": application,
        "refresh": refresh_queue,
        "execute_button": execute_button,
        "approve_button": approve_button,
        "reject_button": reject_button,
        "proposal_dropdown": proposal_dropdown,
        "reviewer": reviewer, "reason": reason,
        "confirm_review": confirm_review, "confirm_execution": confirm_execution
    }
