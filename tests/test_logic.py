"""Tests for logic.py — run command, review command, source parsing, provider resolution."""

from datetime import date
from unittest.mock import MagicMock, patch

import pytest
import typer

from social_reader import cli, core, fetcher
from social_reader.core import ProviderSetupError, SocialReaderError
from social_reader.fetcher import SocialPost


class TestTypedErrors:
    def test_error_hierarchy(self):
        assert issubclass(ProviderSetupError, SocialReaderError)

    def test_provider_setup_error_message(self):
        err = ProviderSetupError("bad provider")
        assert "bad provider" in str(err)


def test_parse_sources_valid():
    """Valid sources parsed correctly."""
    assert core._parse_sources("bluesky,mastodon") == ["bluesky", "mastodon"]
    assert core._parse_sources("bluesky") == ["bluesky"]


def test_parse_sources_invalid():
    """Typer.Exit raised for unknown sources."""
    with pytest.raises(typer.Exit):
        core._parse_sources("invalid")


@patch("social_reader.core.fetch_bluesky_posts")
@patch("social_reader.core.fetch_mastodon_posts")
def test_fetch_all_posts(mock_masto, mock_bsky):
    """Posts fetched from specified sources."""
    mock_bsky.return_value = [MagicMock(spec=SocialPost)]
    mock_masto.return_value = [MagicMock(spec=SocialPost)]

    res = core._fetch_all_posts(["bluesky", "mastodon"])
    assert len(res) == 2
    mock_bsky.assert_called_once()
    mock_masto.assert_called_once()


@patch("social_reader.cli.resolve_provider", return_value=MagicMock())
@patch("social_reader.cli._fetch_all_posts")
@patch("social_reader.cli.score_posts")
@patch("social_reader.cli.format_digest")
@patch("social_reader.cli.db_store.init_db")
def test_run_command_dry_run(mock_init, mock_format, mock_score, mock_fetch, mock_prov):
    """Dry run prints digest without writing."""
    mock_fetch.return_value = [
        SocialPost(
            platform="bluesky",
            author_handle="u",
            author_display_name="U",
            text="Some long post text here",
            post_url="url",
            reply_count=0,
            like_count=0,
            created_at=date(2026, 6, 1).isoformat(),
        )
    ]
    mock_score.return_value = []
    mock_format.return_value = "DIGEST_CONTENT"

    # Run the command
    cli.run(dry_run=True)

    mock_fetch.assert_called_once()
    mock_score.assert_called_once()
    mock_format.assert_called_once()


@patch("social_reader.cli.db_store.init_db")
@patch("social_reader.cli.db_store.get_new_candidates")
@patch("typer.prompt")
def test_review_command_empty(mock_prompt, mock_get, mock_init):
    """Review command handles no candidates."""
    mock_get.return_value = []
    with pytest.raises(typer.Exit):
        cli.review()
    mock_prompt.assert_not_called()


@patch("social_reader.cli.db_store.init_db")
@patch("social_reader.cli.db_store.get_status_summary")
def test_status_command(mock_get, mock_init):
    """Status command shows summary."""
    mock_get.return_value = {"new": 5, "replied": 2}
    cli.status()
    mock_get.assert_called_once()


@patch("social_reader.cli.db_store.init_db")
@patch("social_reader.cli.db_store.clear_new_candidates")
def test_clear_command(mock_clear, mock_init):
    """Clear command calls clear_new_candidates."""
    from typer.testing import CliRunner

    runner = CliRunner()

    mock_clear.return_value = 10

    # Use force to skip confirmation
    result = runner.invoke(cli.app, ["clear", "--force"])

    assert result.exit_code == 0
    assert "Done. Cleared 10 candidates." in result.output
    mock_clear.assert_called_once_with(core.config.STORE_PATH, None)


@patch("social_reader.fetcher.bluesky.fetch_posts")
def test_bluesky_posts_are_unique_and_replies_can_be_left_out(mock_fetch):
    def post(n, **record):
        return {
            "uri": f"at://did/app.bsky.feed.post/{n}",
            "author": {"handle": "a.example"},
            "record": {"text": f"post {n}", **record},
        }

    mock_fetch.side_effect = lambda *a, **k: [post(1), post(2, reply={"parent": {}})]
    both = fetcher.fetch_bluesky_posts(["ai", "work"], sort="top", since="2026-12-20T00:00:00Z")
    assert [p.text for p in both] == ["post 1", "post 2"]
    assert mock_fetch.call_args.kwargs["sort"] == "top"
    assert mock_fetch.call_args.kwargs["since"] == "2026-12-20T00:00:00Z"
    assert [p.text for p in fetcher.fetch_bluesky_posts(["ai"], skip_replies=True)] == ["post 1"]


@patch("social_reader.core.fetch_bluesky_posts", return_value=[])
def test_since_hours_reaches_the_search(mock_bsky):
    core._fetch_all_posts(["bluesky"], 96)
    assert mock_bsky.call_args.kwargs["since"].endswith("Z")
    core._fetch_all_posts(["bluesky"])
    assert mock_bsky.call_args.kwargs["since"] is None
