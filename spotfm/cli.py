import argparse
import csv
import logging
import os
import shlex
import subprocess
import sys
import tempfile
from logging.handlers import RotatingFileHandler

from spotfm import utils
from spotfm.spotify import client as spotify_client
from spotfm.spotify import constants as spotify_constants
from spotfm.spotify import dupes as spotify_dupes
from spotfm.spotify import misc as spotify_misc
from spotfm.spotify import plays as spotify_plays


def _positive_int(value):
    """Validate that a value is a positive integer."""
    ivalue = int(value)
    if ivalue <= 0:
        raise argparse.ArgumentTypeError(f"{value} is not a positive integer")
    return ivalue


def _non_negative_int(value):
    """Validate that a value is a non-negative integer."""
    ivalue = int(value)
    if ivalue < 0:
        raise argparse.ArgumentTypeError(f"{value} is not a non-negative integer")
    return ivalue


def _format_play(play_dict):
    """Format a play dict as 'artist - title - period_plays - total_plays - url'."""
    return (
        f"{play_dict['artist']} - {play_dict['title']} - {play_dict['period_plays']} - "
        f"{play_dict['total_plays']} - {play_dict['url']}"
    )


def _format_feed_play(play):
    """Format a play-feed row as 'played_at - artist - title - url'."""
    return f"{play['played_at']} - {play['artist']} - {play['title']} - {play['url']}"


def _print_duplicate_ids(duplicates):
    """Print duplicate-ID results as CSV rows to stdout: playlists,artists,track."""
    writer = csv.writer(sys.stdout, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    for dup in duplicates:
        writer.writerow([dup["playlists"], dup["artists"] or "", dup["track_name"]])


def _print_duplicate_names(duplicates):
    """Print fuzzy-matched pairs as CSV rows to stdout: playlists1,playlists2,artists1,artists2,track1,track2,score."""
    writer = csv.writer(sys.stdout, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    for dup in duplicates:
        writer.writerow(
            [
                dup["playlists1"],
                dup["playlists2"],
                dup["artists1"],
                dup["artists2"],
                dup["track1"],
                dup["track2"],
                f"{dup['score']:.2f}",
            ]
        )


def recent_plays(period, plays_minimum, period_minimum, interactive, config):
    filters = spotify_plays.resolve_filters(
        config, period=period, plays_minimum=plays_minimum, period_minimum=period_minimum
    )

    try:
        tracks = spotify_plays.recent_plays(**filters)
    except ValueError as exc:
        print(f"Error: {exc}")
        return

    if not tracks:
        print("No results found.")
        return

    if interactive:
        lines = sorted({_format_play(s) for s in tracks})
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR", "vim")
        editor_args = shlex.split(editor)
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines))
            tmp = f.name
        try:
            result = subprocess.run([*editor_args, tmp])
        finally:
            os.unlink(tmp)
        if result.returncode != 0:
            print(f"Editor command {' '.join(editor_args)} exited with status {result.returncode}.")
            return
    else:
        # Stream output in non-interactive mode
        for track in tracks:
            print(_format_play(track))


def count_tracks(playlists_pattern=None):
    results = spotify_misc.count_tracks(playlists_pattern)
    liked = spotify_misc.count_liked_tracks()
    print(f"tracks: {results}")
    print(f"liked tracks: {liked}")


def count_tracks_by_playlists():
    results = spotify_misc.count_tracks_by_playlists()
    for playlist, count in results:
        print(f"{playlist}: {count}")


def update_playlists(client, excluded_playlists, playlists_pattern=None):
    client.update_playlists(excluded_playlists, playlists_pattern)


def spotify_cli(args, config):
    client = spotify_client.Client(
        config["spotify"]["client_id"],
        config["spotify"]["client_secret"],
    )

    match args.command:
        case "count-tracks-by-playlists":
            count_tracks_by_playlists()
        case "count-tracks":
            count_tracks(args.playlists)
        case "update-playlists":
            update_playlists(client, config["spotify"]["excluded_playlists"], args.playlists)
            if hasattr(args, "log_counts") and args.log_counts:
                spotify_misc.log_track_counts(config)
        case "update-liked":
            spotify_misc.update_liked_tracks(client.client)
            spotify_misc.log_track_counts(config)
        case "add-tracks-from-file":
            spotify_misc.add_tracks_from_file(client, args.file)
        case "add-tracks-from-file-batch":
            spotify_misc.add_tracks_from_file_batch(client, args.file)
        case "remove-tracks-from-playlist":
            if not args.playlists or not args.file:
                print("Error: remove-tracks-from-playlist requires both -p/--playlists and -f/--file")
                return
            if len(args.playlists) != 1:
                print(f"Error: remove-tracks-from-playlist accepts exactly one playlist (got {len(args.playlists)})")
                return
            client_read_write = spotify_client.Client(
                config["spotify"]["client_id"],
                config["spotify"]["client_secret"],
                scope=spotify_constants.SCOPE,
            )
            spotify_misc.remove_tracks_from_file(client_read_write, args.playlists[0], args.file)
        case "discover-from-playlists":
            client_read_write = spotify_client.Client(
                config["spotify"]["client_id"],
                config["spotify"]["client_secret"],
                scope=spotify_constants.SCOPE,
            )
            spotify_misc.discover_from_playlists(
                client_read_write, config["spotify"]["discover_playlist"], config["spotify"]["sources_playlists"]
            )
        case "find-duplicate-ids":
            excluded = config["spotify"].get("excluded_playlists", [])
            duplicates = spotify_dupes.find_duplicate_ids(excluded_playlist_ids=excluded)
            _print_duplicate_ids(duplicates)
        case "find-duplicate-names":
            excluded = config["spotify"].get("excluded_playlists", [])
            threshold = args.threshold if hasattr(args, "threshold") else 95
            duplicates = spotify_dupes.find_duplicate_names(excluded_playlist_ids=excluded, threshold=threshold)
            _print_duplicate_names(duplicates)
        case "find-relinked-tracks":
            excluded = config["spotify"].get("excluded_playlists", [])
            relinked = spotify_misc.find_relinked_tracks(
                client.client, excluded_playlist_ids=excluded, output_file=args.output
            )
            if not args.output:
                for track in relinked:
                    print(
                        f"Relinked - {track['playlist_name']} - {track['original_track']} -> {track['replacement_track']} - {track['original_id']} - {track['replacement_id']}"
                    )
        case "list-playlists-with-track-counts":
            playlists = spotify_misc.list_playlists_with_track_counts()
            total_entries = 0
            for name, p_id, count in playlists:
                print(f"{name} ({p_id}): {count} tracks")
                total_entries += count
            print(f"TOTAL playlist entries: {total_entries}")
        case "find-tracks":
            tracks = spotify_misc.find_tracks_by_criteria(
                playlist_patterns=args.playlists,
                start_date=args.start_date,
                end_date=args.end_date,
                genre_pattern=args.genre,
                output_file=args.output,
            )
            if not args.output:  # Only print to console if no output file specified
                for track in tracks:
                    print(
                        f"{track['artist_names']} - {track['track_name']} - "
                        f"{track['album_name']} - {track['release_year']} - "
                        f"{track['artist_genres']}"
                    )
        case "find-liked-only":
            tracks = spotify_misc.find_liked_only_tracks(output_file=args.output)
            if not args.output:  # Only print to console if no output file specified
                for track in tracks:
                    print(
                        f"{track['artist_names']} - {track['track_name']} - "
                        f"{track['album_name']} - {track['release_year']} - "
                        f"{track['artist_genres']}"
                    )
        case "sync-plays":
            inserted = spotify_plays.sync_plays(client.client)
            print(f"Stored {inserted} new plays.")
        case "recent-plays":
            recent_plays(args.period, args.plays_minimum, args.period_minimum, args.interactive, config)
        case "plays-feed":
            feed = spotify_plays.play_feed(window=args.window, page=args.page)
            if not feed["plays"]:
                print("No plays found.")
            else:
                for play in feed["plays"]:
                    print(_format_feed_play(play))
                window_label = "all time" if feed["window"] == "all" else f"last {feed['window']} days"
                print(f"Page {feed['page']}/{feed['total_pages']} — {feed['total']} plays ({window_label})")
        case "import-history":
            if not args.file:
                print("Error: import-history requires -f/--file (JSON file or export directory)")
                return
            total = spotify_plays.import_history(args.file)
            print(f"Read {total} plays from history export.")


def build_parser():
    """Build the CLI argument parser.

    Each spotify command is a nested subparser so argparse enforces flag/command
    compatibility: `spfm spotify <command> [flags]` rejects flags that the command
    does not take (exit code 2) instead of silently ignoring them.
    """
    parser = argparse.ArgumentParser(
        prog="spotfm",
    )
    parser.add_argument("--info", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    subparsers = parser.add_subparsers(required=True, dest="group")

    spotify_parser = subparsers.add_parser("spotify", help="Spotify library commands")
    commands = spotify_parser.add_subparsers(dest="command", required=True, metavar="command")

    def add_command(name, help_text):
        cmd = commands.add_parser(name, help=help_text)
        cmd.set_defaults(command=name)
        return cmd

    def add_playlists_flag(cmd):
        cmd.add_argument(
            "-p",
            "--playlists",
            nargs="+",
            help="Playlist ID(s) or name pattern(s) (use %% as wildcard for LIKE syntax)",
        )

    def add_file_flag(cmd):
        cmd.add_argument(
            "-f",
            "--file",
            help="Input file (history export for import-history, track list for add/remove-tracks-from-file)",
        )

    def add_output_flag(cmd):
        cmd.add_argument("-o", "--output", help="Output CSV file path")

    cmd = add_command("count-tracks", "Count tracks overall and liked")
    add_playlists_flag(cmd)
    add_command("count-tracks-by-playlists", "Count tracks per playlist")
    cmd = add_command("update-playlists", "Sync playlists to the local database")
    add_playlists_flag(cmd)
    cmd.add_argument(
        "--log-counts",
        action="store_true",
        help="Log track counts to CSV after update-playlists (configurable via spotfm.toml: track_counts_log, new_tracks_pattern)",
    )
    cmd = add_command("add-tracks-from-file", "Add tracks from a file to the discover playlist")
    add_file_flag(cmd)
    cmd = add_command("add-tracks-from-file-batch", "Add tracks from a file to the discover playlist in batches")
    add_file_flag(cmd)
    cmd = add_command("remove-tracks-from-playlist", "Remove tracks listed in a file from a playlist")
    add_playlists_flag(cmd)
    add_file_flag(cmd)
    add_command("discover-from-playlists", "Discover new tracks from source playlists")
    add_command("find-duplicate-ids", "Find tracks appearing in multiple playlists (exact ID match)")
    cmd = add_command("find-duplicate-names", "Find tracks with similar names (fuzzy match)")
    cmd.add_argument(
        "-t", "--threshold", type=int, default=95, help="Similarity threshold for fuzzy matching (0-100, default 95)"
    )
    cmd = add_command("find-relinked-tracks", "Find tracks that were relinked to a replacement ID")
    add_output_flag(cmd)
    add_command("list-playlists-with-track-counts", "List playlists with their track counts")
    cmd = add_command("find-tracks", "Find tracks by playlist/date/genre/liked filters")
    add_playlists_flag(cmd)
    cmd.add_argument("--start-date", help="Filter by album release start date (YYYY-MM-DD)")
    cmd.add_argument("--end-date", help="Filter by album release end date (YYYY-MM-DD)")
    cmd.add_argument("--genre", help="Filter by genre using a regex pattern")
    add_output_flag(cmd)
    cmd = add_command("find-liked-only", "Find liked tracks not present in any playlist")
    add_output_flag(cmd)
    add_command("update-liked", "Sync liked songs to the local database")
    add_command("sync-plays", "Poll Spotify recently-played and store new plays")
    cmd = add_command("recent-plays", "Show most played tracks within a period")
    cmd.add_argument(
        "--period",
        default=None,
        type=_positive_int,
        help="Period in days to count plays within for recent-plays (default: config value or 90)",
    )
    cmd.add_argument(
        "-s",
        "--plays-minimum",
        default=None,
        type=_non_negative_int,
        help="Minimum total plays to include in recent-plays results (default: config value or 2)",
    )
    cmd.add_argument(
        "--period-minimum",
        default=None,
        type=_non_negative_int,
        help="Minimum plays in the period window for recent-plays (default: config value or 2)",
    )
    cmd.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Open recent-plays results in $EDITOR (or vim) with deduplication",
    )
    cmd = add_command("plays-feed", "Browse stored plays, newest first, paginated")
    cmd.add_argument(
        "--window",
        default=spotify_plays.DEFAULT_FEED_WINDOW,
        choices=list(spotify_plays.FEED_WINDOWS),
        help=f"Time window for plays-feed (default: {spotify_plays.DEFAULT_FEED_WINDOW})",
    )
    cmd.add_argument(
        "--page",
        default=1,
        type=_positive_int,
        help="Page number for plays-feed (default: 1)",
    )
    cmd = add_command("import-history", "Import plays from a Spotify history export")
    add_file_flag(cmd)

    return parser


def main():
    # Set root logger to INFO to pass messages through to the file handler (INFO level).
    # Raised to DEBUG after arg parsing only when -v/--verbose is set.
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    # Always-on audit log file (with fallback to console-only if filesystem unavailable)
    try:
        utils.WORK_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(utils.LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root_logger.addHandler(file_handler)
    except (PermissionError, OSError) as e:
        # Filesystem issue (e.g. permission denied, read-only home) — fall back to console-only
        print(f"Warning: Could not create audit log at {utils.LOG_FILE}: {e}", file=sys.stderr)

    # Console handler (stderr) — level set based on flags after arg parsing
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    console_handler.setLevel(logging.WARNING)  # Default: only warnings/errors
    root_logger.addHandler(console_handler)

    args = build_parser().parse_args()

    # Set console handler level based on flags
    console_handler.setLevel(logging.WARNING)  # Default
    if args.info:
        console_handler.setLevel(logging.INFO)
    if args.verbose:
        console_handler.setLevel(logging.DEBUG)
        root_logger.setLevel(logging.DEBUG)  # Enable debug records only when -v is set

    config = utils.parse_config()

    match args.group:
        case "spotify":
            spotify_cli(args, config)


if __name__ == "__main__":
    main()
