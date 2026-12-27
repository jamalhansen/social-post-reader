"""Social Post Reader — daily digest of reply candidates from Bluesky and Mastodon.

Fetches text-heavy posts matching your configured keywords, scores them for
reply value using an LLM, generates a one-sentence "your angle" for each
candidate, and appends a digest to today's Obsidian daily note.

Usage:
    uv run social_post_reader.py run
    uv run social_post_reader.py run --sources bluesky,mastodon --dry-run
    uv run social_post_reader.py review
    uv run social_post_reader.py status
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from local_first_common.cli import (
    dry_run_option,
    json_option,
    no_llm_option,
    resolve_dry_run,
    resolve_provider,
)
from local_first_common.obsidian import append_to_daily_note, get_daily_note_path
from local_first_common.providers import PROVIDERS

from . import config
from . import store as db_store
from .core import (
    ProviderSetupError,
    _fetch_all_posts,
    _parse_sources,
)
from .fetcher import filter_posts
from .scorer import format_digest, score_posts

app = typer.Typer(help="Daily digest of social posts worth replying to.")


@app.command()
def run(
    sources: Annotated[
        str,
        typer.Option("--sources", "-s", help="Comma-separated: bluesky, mastodon"),
    ] = "bluesky,mastodon",
    provider_name: Annotated[
        str,
        typer.Option("--provider", "-p", help="LLM provider for scoring"),
    ] = config.DEFAULT_PROVIDER,
    model: Annotated[
        str | None,
        typer.Option("--model", "-m", help="Override provider's default model"),
    ] = None,
    threshold: Annotated[
        float,
        typer.Option("--threshold", "-t", help="Minimum score to include (0.0–1.0)"),
    ] = config.DEFAULT_THRESHOLD,
    max_candidates: Annotated[
        int,
        typer.Option("--max", help="Maximum candidates in the digest"),
    ] = config.DEFAULT_MAX_CANDIDATES,
    top: Annotated[
        int,
        typer.Option("--top", help="Mark the N best candidates as the day's picks (rated with /rate-replies)"),
    ] = config.DEFAULT_TOP_PICKS,
    since_hours: Annotated[
        int,
        typer.Option("--since-hours", help="Ignore posts older than N hours (0 = no limit)"),
    ] = config.DEFAULT_SINCE_HOURS,
    score_limit: Annotated[
        int,
        typer.Option("--limit", "-l", help="Max posts to send to the LLM for scoring"),
    ] = config.DEFAULT_SCORE_LIMIT,
    store_path: Annotated[
        str,
        typer.Option("--store", help="SQLite DB path for tracking"),
    ] = config.STORE_PATH,
    dry_run: Annotated[bool, dry_run_option()] = False,
    no_llm: Annotated[bool, no_llm_option()] = False,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show score for every post"),
    ] = False,
    no_store: Annotated[
        bool,
        typer.Option("--no-store", help="Skip writing to SQLite"),
    ] = False,
    english_only: Annotated[
        bool,
        typer.Option(
            "--english-only/--no-english-only",
            help="Drop non-English posts before scoring",
        ),
    ] = True,
    obsidian: Annotated[
        bool,
        typer.Option(
            "--obsidian/--no-obsidian",
            help="Also append the digest to today's daily note (off by default since 2026-10-07: the picks "
            "are reviewed with /rate-replies instead)",
        ),
    ] = False,
) -> None:
    """Fetch posts, score them, and write a reply-candidates digest."""
    if verbose:
        logging.basicConfig(level=logging.DEBUG)

    dry_run = resolve_dry_run(dry_run, no_llm)

    source_list = _parse_sources(sources)

    try:
        llm = resolve_provider(PROVIDERS, provider_name, model, no_llm=no_llm, tool_name="social-post-reader")
    except ProviderSetupError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from None
    except Exception as e:  # noqa: BLE001 - top-level CLI boundary: report cleanly and exit, don't show a raw traceback
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from None

    today = datetime.now().astimezone().date().isoformat()
    all_posts = _fetch_all_posts(source_list, since_hours)

    if not all_posts:
        typer.echo("No posts fetched. Check your keywords and network.")
        raise typer.Exit(0)

    # Age, length, and language pre-filter
    before = len(all_posts)
    all_posts = filter_posts(
        all_posts,
        since_hours=since_hours,
        min_words=config.DEFAULT_MIN_WORDS,
        english_only=english_only,
    )
    if before != len(all_posts):
        typer.echo(f"  → {len(all_posts)} remain after pre-filter (dropped {before - len(all_posts)})")

    # Deduplicate against store if enabled
    if not no_store and not dry_run:
        db_store.init_db(store_path)
        unseen = [p for p in all_posts if not db_store.is_seen(p.post_url, store_path)]
        typer.echo(f"  → {len(unseen)} unseen (skipping {len(all_posts) - len(unseen)} already stored)")
        all_posts = unseen

    # Cap before scoring: sort by engagement (reply + like) so we send the most active posts
    if score_limit and len(all_posts) > score_limit:
        all_posts.sort(key=lambda p: p.reply_count + p.like_count, reverse=True)
        typer.echo(f"  → Capped at {score_limit} posts for scoring (sorted by engagement)")
        all_posts = all_posts[:score_limit]

    # Jamal's verdicts on earlier picks steer the scorer (store.examples); the model's own
    # unrated picks fill in behind them.
    examples = None
    if not no_store and not dry_run:
        db_store.init_db(store_path)
        examples = db_store.examples(store_path)
        shown = sum(len(v) for v in examples.values())
        if shown:
            typer.echo(f"  → {shown} earlier verdicts/picks shown to the scorer")

    typer.echo(f"Scoring {len(all_posts)} posts...")

    scored = score_posts(all_posts, config.PROFILE, llm, threshold=threshold, verbose=verbose, examples=examples)
    typer.echo(f"Found {len(scored)} candidates above threshold {threshold}")

    digest = format_digest(scored, today, max_posts=max_candidates)

    if dry_run:
        typer.echo("\n" + digest)
        typer.echo("\nDone. Dry run — nothing written.")
        return

    # Write to SQLite
    if not no_store:
        for sc in scored:
            db_store.upsert_candidate(sc, today, store_path)
        typer.echo(f"Stored {min(len(scored), max_candidates)} candidates in {store_path}")
        picks = db_store.mark_picks(today, top, store_path)
        typer.echo(f"Today's picks ({len(picks)}): rate them with /rate-replies or `social-reader verdict pending`")

    # Append to daily note
    if obsidian:
        try:
            # Fixed 2026-10-06: this passed a str vault_root and called
            # append_to_daily_note(digest, vault_root=...), which takes (note_path, content),
            # so it always raised and fell through to the warning below -- the append never
            # ran. Daily notes live in Timeline/, as transcription-summarizer writes them.
            vault_path = os.environ.get("OBSIDIAN_VAULT")
            if not vault_path:
                raise RuntimeError("OBSIDIAN_VAULT is not set")
            note_path = get_daily_note_path(
                vault_root=Path(vault_path).expanduser(),
                note_date=datetime.now().astimezone().date(),
                subdir=config.DAILY_NOTE_DIR,
            )
            append_to_daily_note(note_path, digest)
            typer.echo(f"Appended digest to {note_path}")
        except Exception as e:  # noqa: BLE001 - the digest is still printed below either way; a write failure should degrade, not crash after the real work (fetch+score) already succeeded
            typer.echo(f"Warning: could not write to daily note: {e}", err=True)
            typer.echo(digest)
    else:
        typer.echo("\n" + digest)

    candidates_written = min(len(scored), max_candidates)
    typer.echo(
        f"\nDone. Posts fetched: {len(all_posts)}, Scored: {len(scored)}, Candidates written: {candidates_written}"
    )


@app.command()
def review(
    store_path: Annotated[
        str,
        typer.Option("--store", help="SQLite DB path"),
    ] = config.STORE_PATH,
    date_str: Annotated[
        str | None,
        typer.Option("--date", "-d", help="Review candidates for a specific date (YYYY-MM-DD)"),
    ] = None,
) -> None:
    """Interactively mark candidates as replied or skipped."""
    db_store.init_db(store_path)
    today = date_str or datetime.now().astimezone().date().isoformat()
    candidates = db_store.get_new_candidates(today, store_path)

    if not candidates:
        typer.echo(f"No new candidates for {today}.")
        raise typer.Exit(0)

    typer.echo(f"\nReview candidates for {today} — (r)eplied / (s)kip / (q)uit\n")

    replied = skipped = 0
    for row in candidates:
        metadata = [f"Platform: {row['platform']}"]
        if row.get("search_term"):
            metadata.append(f"Term: {row['search_term']}")
        metadata.append(f"Score: {row['score']:.2f}")

        typer.echo(f"@{row['author_handle']} [{'  |  '.join(metadata)}]")
        typer.echo(f"  {row['text'][:120]}")
        if row.get("angle"):
            typer.echo(f"  → {row['angle']}")
        typer.echo(f"  {row['post_url']}")

        choice = typer.prompt("  Action", default="s").strip().lower()
        if choice == "q":
            break
        elif choice == "r":
            db_store.mark_candidate(row["post_url"], "replied", store_path)
            replied += 1
        else:
            db_store.mark_candidate(row["post_url"], "skipped", store_path)
            skipped += 1
        typer.echo()

    typer.echo(f"Done. Replied: {replied}, Skipped: {skipped}")


verdict_app = typer.Typer(
    help="Jamal's verdicts on the day's picks: the scorer's teacher and its scorecard.", no_args_is_help=True
)
app.add_typer(verdict_app, name="verdict")


def _echo_json(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


@verdict_app.command("pending")
def verdict_pending(
    limit: Annotated[int, typer.Option("--limit", "-n", help="How many unrated picks to show")] = 6,
    days: Annotated[int, typer.Option("--days", help="Look back this many days")] = 7,
    store_path: Annotated[str, typer.Option("--store", help="SQLite DB path")] = config.STORE_PATH,
    as_json: Annotated[bool, json_option()] = False,
) -> None:
    """Recent picks not yet rated. Blind by design: the skill hides score and angle until after the verdict."""
    db_store.init_db(store_path)
    rows = db_store.verdict_pending(store_path, limit=limit, days=days)
    if as_json:
        _echo_json(rows)
        return
    if not rows:
        typer.echo("No unrated picks.")
        return
    for i, r in enumerate(rows, 1):
        typer.echo(
            f"{i}. [{r['id']}] {r['date']} {r['platform']} @{r['author_handle']}\n   {r['text'][:200]}\n   {r['post_url']}"
        )


@verdict_app.command("set")
def verdict_set(
    ref: Annotated[str, typer.Argument(help="Candidate id, URL, or URL fragment")],
    verdict: Annotated[str, typer.Argument(help="reply (yes, and I want to answer it) | keep | dismiss")],
    note: Annotated[str | None, typer.Option("--note", help="Why -- the scorer reads this")] = None,
    store_path: Annotated[str, typer.Option("--store", help="SQLite DB path")] = config.STORE_PATH,
) -> None:
    """Record Jamal's verdict on one pick."""
    db_store.init_db(store_path)
    try:
        row = db_store.set_verdict(ref, verdict, store_path, note)
    except (LookupError, ValueError) as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1) from None
    agreed = "agreed" if bool(row["pick"]) == (verdict in ("reply", "keep")) else "DISAGREED"
    typer.echo(
        f"#{row['id']} @{row['author_handle']}: {verdict} (model scored {row['score']:.2f}, pick={row['pick']}, {agreed})"
    )


@verdict_app.command("stats")
def verdict_stats(
    store_path: Annotated[str, typer.Option("--store", help="SQLite DB path")] = config.STORE_PATH,
    as_json: Annotated[bool, json_option()] = False,
) -> None:
    """Model-vs-Jamal agreement on rated picks, overall and by score band."""
    db_store.init_db(store_path)
    st = db_store.verdict_stats(store_path)
    if as_json:
        _echo_json(st)
        return
    if not st["rated"]:
        typer.echo("No verdicts yet.")
        return
    pct = round(100 * st["agreed"] / st["rated"])
    v = st["verdicts"]
    typer.echo(
        f"rated: {st['rated']}  agreed: {st['agreed']}  agreement: {pct}%  (reply {v['reply']}, keep {v['keep']}, dismiss {v['dismiss']})"
    )
    for band, b in st["bands"].items():
        typer.echo(f"  score {band}: {b['rated']} rated, {b['positive']} positive, {b['agreed']} agreed")


@app.command()
def status(
    store_path: Annotated[
        str,
        typer.Option("--store", help="SQLite DB path"),
    ] = config.STORE_PATH,
) -> None:
    """Show a summary of stored candidates by status."""
    db_store.init_db(store_path)
    summary = db_store.get_status_summary(store_path)
    if not summary:
        typer.echo("No candidates in store yet.")
        return

    typer.echo("\nCandidate status summary:")
    for status_name, count in sorted(summary.items()):
        typer.echo(f"  {status_name:10} {count}")


@app.command()
def clear(
    store_path: Annotated[
        str,
        typer.Option("--store", help="SQLite DB path"),
    ] = config.STORE_PATH,
    date_str: Annotated[
        str | None,
        typer.Option("--date", "-d", help="Clear candidates for a specific date (YYYY-MM-DD)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Skip confirmation prompt"),
    ] = False,
) -> None:
    """Mark all 'new' candidates as 'skipped' to clear the backlog."""
    db_store.init_db(store_path)

    target = f"for {date_str}" if date_str else "across all dates"
    if not force:
        confirm = typer.confirm(f"Mark all 'new' candidates as 'skipped' {target}?")
        if not confirm:
            raise typer.Abort()

    count = db_store.clear_new_candidates(store_path, date_str)
    typer.echo(f"Done. Cleared {count} candidates.")


if __name__ == "__main__":
    app()
