#!/usr/bin/env python3
"""Multi-account IMAP MCP server for Claude Code."""

from datetime import date

from mcp.server.fastmcp import FastMCP

import imap_client
from config import load_config

CONFIG = load_config()

mcp = FastMCP("imap-mcp")


@mcp.tool()
def list_accounts() -> list[dict]:
    """List the configured IMAP accounts (name, host, username)."""
    return [
        {"name": a.name, "host": a.host, "username": a.username}
        for a in CONFIG.accounts.values()
    ]


@mcp.tool()
def list_folders(account: str) -> list[dict]:
    """List the IMAP folders of an account.

    Args:
        account: Account identifier (e.g. personal, work)

    Returns:
        List of dicts {name, delim, flags}.
    """
    return imap_client.list_folders(CONFIG.get_account(account))


@mcp.tool()
def search_emails(
    account: str,
    folder: str | None = None,
    limit: int | None = None,
    headers_only: bool | None = None,
    unseen: bool | None = None,
    from_: str | None = None,
    to: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    since: str | None = None,
    before: str | None = None,
    mark_seen: bool = False,
    flagged: bool | None = None,
    answered: bool | None = None,
    text: str | None = None,
    query: str | None = None,
) -> list[dict]:
    """Search emails in one account, or in all of them, with combinable filters.
    By default, does NOT mark the messages as read. All filters are combined
    with AND: a message is returned only if it matches every given filter.

    Args:
        account: Account identifier (e.g. personal, work), or "*" to
            search every account (each result then carries an `account`
            field; `limit` applies per account; a failing account returns an
            {account, error} entry without blocking the others)
        folder: Folder to scan (default INBOX). Sent, Drafts, Trash, Junk
            and Archive are resolved per account through SPECIAL-USE
        limit: Maximum number of results (most recent first)
        headers_only: If True, does not load the message body (faster)
        unseen: True = unread only, False = read only, None = all
        from_: Filter on the sender (substring)
        to: Filter on the recipient (substring)
        subject: Filter on the subject (substring)
        body: Filter on the body (substring)
        since: Inclusive minimum date, format YYYY-MM-DD
        before: Exclusive maximum date, format YYYY-MM-DD
        mark_seen: If True, marks the returned messages as read (default False)
        flagged: True = flagged (\\Flagged) only, False = not flagged, None = all
        answered: True = answered only, False = not answered, None = all
        text: Full-text search (IMAP TEXT) in the subject, the body and the
            headers. Several words are searched separately: each word must
            appear somewhere in the message. Must not be empty or blank.
            Quotes around words are ignored ("invoice EDF" searches both
            words separately, not the exact phrase).
            Accented text is sent as UTF-8.
        query: Alias (synonym) of text, for callers that use that name.
            Giving both text and query with different values is an error.

    Matching depends on the IMAP server: some servers match substrings,
    while Gmail only finds whole words (searching "invoic" will not find
    "invoice" on Gmail).

    Returns:
        List of dicts {uid, message_id, date, from, to, subject, flags, size}.
        message_id is the RFC 822 Message-ID (angle brackets included), to be
        passed as is as in_reply_to to save_draft. If headers_only=False, each
        entry also contains text_preview (500 chars, text taken from the HTML
        when the message has no text part).
    """
    text = imap_client.resolve_text(text, query)
    names = list(CONFIG.accounts) if account == "*" else [account]
    results: list[dict] = []
    for name in names:
        try:
            found = _search_one(name, folder, limit, headers_only, unseen, from_, to,
                                subject, body, since, before, mark_seen, flagged, answered,
                                text)
        except Exception as e:
            # With "*", a failing account must not bring down the others.
            if account != "*":
                raise
            results.append({"account": name, "error": str(e)})
            continue
        if account == "*":
            found = [{"account": name, **item} for item in found]
        results.extend(found)
    return results


def _search_one(name, folder, limit, headers_only, unseen, from_, to,
                subject, body, since, before, mark_seen, flagged, answered,
                text=None):
    """Search a single account (shared body of search_emails)."""
    return imap_client.search_emails(
        account=CONFIG.get_account(name),
        folder=folder or CONFIG.defaults.folder,
        limit=limit if limit is not None else CONFIG.defaults.fetch_limit,
        headers_only=headers_only if headers_only is not None else CONFIG.defaults.headers_only,
        unseen=unseen,
        from_=from_,
        to=to,
        subject=subject,
        body=body,
        since=date.fromisoformat(since) if since else None,
        before=date.fromisoformat(before) if before else None,
        mark_seen=mark_seen,
        flagged=flagged,
        answered=answered,
        text=text,
    )


@mcp.tool()
def get_email(
    account: str,
    uid: str,
    folder: str | None = None,
    include_html: bool = False,
    max_chars: int | None = None,
) -> dict:
    """Fetch the content of an email (text, attachments, HTML on request).
    Does not mark the message as read.

    `text` holds the plain text part, or else the text extracted from the
    HTML (`text_source` = "plain", "html" or "none"): HTML-only emails
    (LinkedIn, platforms, Zendesk) are readable without the raw HTML.

    Args:
        account: Account identifier (e.g. personal, work)
        uid: IMAP UID of the message
        folder: Folder containing the message (default INBOX)
        include_html: True to also get the raw HTML (often very heavy:
            tracking links, CSS, templates). Default False.
        max_chars: Truncates text (and html) to this number of characters;
            the `truncated` field then tells whether anything was cut

    Returns:
        Dict {uid, message_id, in_reply_to, references, reply_to, date, from,
        to, cc, subject, flags, text, text_source, attachments}, plus `html`
        if requested, or {"error": "..."} if the UID is not found.
        If the email carries an invitation (Teams, Outlook, Google Calendar),
        the `calendar` field lists the events: {method, uid, summary, start,
        end, location, organizer, attendees, status, rrule}. `start` and `end`
        are ISO 8601 in local time; `method` is REQUEST (invitation),
        CANCEL (cancellation) or REPLY (an attendee's answer).
        message_id / in_reply_to / references are the raw threading headers
        (angle brackets included).
    """
    return imap_client.get_email(
        CONFIG.get_account(account),
        uid,
        folder or CONFIG.defaults.folder,
        include_html=include_html,
        max_chars=max_chars,
    )


@mcp.tool()
def set_flags(
    account: str,
    uids: list[str],
    flags: list[str],
    value: bool = True,
    folder: str | None = None,
) -> dict:
    """Set or clear IMAP flags (flagged, seen, answered...) on emails.

    Examples: unflag = flags=["flagged"], value=False;
    mark as read = flags=["seen"]; as unread = flags=["seen"], value=False.

    Reversible. \\Deleted is refused: to delete, use move_emails to the
    trash.

    Args:
        account: Account identifier (e.g. personal, work)
        uids: List of IMAP UIDs to change
        flags: Flags to set or clear. Aliases: flagged (follow-up / star),
            seen (read), answered, draft; otherwise a raw IMAP flag or
            keyword (e.g. "\\Flagged", "NonJunk", "$Label1")
        value: True = add (default), False = remove
        folder: Folder of the messages (default INBOX)

    Returns:
        Dict {folder, flags, value, messages: {uid: [flags after]}, missing}.
        `messages` is read back from the server after the change; `missing`
        lists the UIDs not found in the folder.
    """
    return imap_client.set_flags(
        CONFIG.get_account(account),
        uids,
        flags,
        value,
        folder or CONFIG.defaults.folder,
    )


@mcp.tool()
def permanent_delete_emails(account: str, uids: list[str], folder: str) -> dict:
    """PERMANENTLY delete a list of UIDs from a folder (DELETE + EXPUNGE).

    IRREVERSIBLE on the server. The messages do not go to the trash, they
    are erased. For a recoverable move, use move_emails.

    Safeguard: the folder must carry the \\Trash flag on the server. Any
    other folder is refused.

    Args:
        account: Account identifier (e.g. personal, work)
        uids: List of UIDs to erase
        folder: Source folder (must be the trash, e.g. Trash)

    Returns:
        Dict {deleted, folder, uids}.
    """
    return imap_client.permanent_delete_emails(
        CONFIG.get_account(account), uids, folder
    )


@mcp.tool()
def create_folder(account: str, folder: str) -> dict:
    """Create a new IMAP folder on the server.

    The name must follow the server hierarchy. When the delimiter is '.',
    a subfolder of INBOX is written 'INBOX.name' (see list_folders).

    Args:
        account: Account identifier (e.g. personal, work)
        folder: Full name of the folder to create (e.g. INBOX.projects)

    Returns:
        Dict {created, folder}.
    """
    return imap_client.create_folder(CONFIG.get_account(account), folder)


@mcp.tool()
def move_emails(
    account: str,
    uids: list[str],
    dest_folder: str,
    source_folder: str | None = None,
) -> dict:
    """Move emails to another folder (also used to "delete" = move to Trash).

    Non destructive: the messages stay on the server, in the destination folder.

    Args:
        account: Account identifier (e.g. personal, work)
        uids: List of IMAP UIDs to move
        dest_folder: Destination folder (e.g. Trash, Archives, ToDo.2026)
        source_folder: Source folder (default INBOX)

    Returns:
        Dict {moved, source, dest, uids}.
    """
    return imap_client.move_emails(
        CONFIG.get_account(account),
        uids,
        dest_folder,
        source_folder or CONFIG.defaults.folder,
    )


@mcp.tool()
def delete_folder(account: str, folder: str) -> dict:
    """Delete an IMAP folder. Destructive, not reversible on the server.

    Safeguards: refuses INBOX, non-empty folders and folders with
    subfolders. To clean up, first move the messages and subfolders
    elsewhere with move_emails.

    Args:
        account: Account identifier (e.g. personal, work)
        folder: Name of the folder to delete (e.g. Old)

    Returns:
        Dict {deleted, folder}.
    """
    return imap_client.delete_folder(CONFIG.get_account(account), folder)


@mcp.tool()
def download_attachments(
    account: str,
    uid: str,
    save_dir: str,
    folder: str | None = None,
) -> dict:
    """Download every attachment of an email to a local directory.

    Args:
        account: Account identifier (e.g. personal, work)
        uid: IMAP UID of the message
        save_dir: Local destination directory (created if missing)
        folder: IMAP folder containing the message (default INBOX)

    Returns:
        Dict {uid, saved: [{filename, path, size}]}.
    """
    return imap_client.download_attachments(
        CONFIG.get_account(account),
        uid,
        save_dir,
        folder or CONFIG.defaults.folder,
    )


@mcp.tool()
def save_draft(
    account: str,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    html_body: str | None = None,
    attachments: list[str] | None = None,
    drafts_folder: str = "Drafts",
) -> dict:
    """Create a draft in the Drafts folder of the account.

    Useful to prepare a reply that the user then sends from their mail client.
    For a clean threaded reply, pass in_reply_to = the message_id field
    returned by get_email or search_emails, and references = the references
    field of the original email followed by its message_id.

    Supports an HTML body (added as an alternative) and attachments (local
    paths of existing files).

    Args:
        account: Account identifier (e.g. personal, work)
        to: List of recipients
        subject: Subject (prefix with "Re: " for a reply)
        body: Plain text body (always required, text/plain fallback)
        cc: Carbon copy recipients (optional)
        bcc: Blind carbon copy recipients (optional)
        in_reply_to: Message-ID of the original email (message_id field of get_email)
        references: References string (optional, default = in_reply_to; for a
            deep thread: references of the original email + " " + its message_id)
        html_body: HTML body (optional, added as multipart/alternative with body)
        attachments: List of local file paths to attach (optional)
        drafts_folder: Drafts folder (default "Drafts")

    Threading headers are normalized before writing (HTML entities
    unescaped, missing angle brackets added back): pass the raw message_id
    as returned by get_email, without escaping or reformatting it.

    Returns:
        Dict {saved, folder, message_id, in_reply_to, references, attachments}.
        in_reply_to and references are the headers actually written in the
        draft, to check afterwards.
    """
    return imap_client.save_draft(
        CONFIG.get_account(account),
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        bcc=bcc,
        in_reply_to=in_reply_to,
        references=references,
        html_body=html_body,
        attachments=attachments,
        drafts_folder=drafts_folder,
    )


@mcp.tool()
def attachments_meta(
    account: str, uids: list[str], folder: str | None = None
) -> dict[str, list[dict]]:
    """List attachment metadata for a list of UIDs without downloading the bodies.

    Uses a raw UID FETCH BODYSTRUCTURE. Much lighter than get_email when
    you only need to know which emails carry a PDF, an image or a given
    file. Handy to sort a mailbox in bulk (e.g. keep only the emails from
    one sender that have a PDF attached).

    Note: returns EVERY leaf MIME part, text/plain and text/html included
    (they are the body of the email, not attachments). To find the real
    attachments, filter on `filename != null` or a non text/* `content_type`.

    Note 2: `size` is the size of the encoded part (usually base64), not
    the size of the decoded file. The decoded size is about 3/4 of this
    value for base64.

    Args:
        account: Account identifier (e.g. personal, work)
        uids: List of IMAP UIDs to inspect
        folder: Source IMAP folder (default INBOX)

    Returns:
        Dict {uid: [{content_type, filename, size, encoding}, ...]}.
        UIDs not found are absent from the dict.
    """
    return imap_client.attachments_meta(
        CONFIG.get_account(account),
        uids,
        folder or CONFIG.defaults.folder,
    )


@mcp.tool()
def unread_count(account: str, folder: str | None = None) -> dict:
    """Count the unread messages of an account / folder.

    Args:
        account: Account identifier (e.g. personal, work)
        folder: Folder (default INBOX)

    Returns:
        Dict {account, folder, unread}.
    """
    f = folder or CONFIG.defaults.folder
    count = imap_client.unread_count(CONFIG.get_account(account), f)
    return {"account": account, "folder": f, "unread": count}


if __name__ == "__main__":
    mcp.run(transport="stdio")
