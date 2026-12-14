"""Services command group -- service-oriented tooling."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

console = Console()

app = typer.Typer(help="Service-oriented commands.")
grimoire_app = typer.Typer(help="Grimoire services commands.")
app.add_typer(grimoire_app, name="grimoire")


@grimoire_app.command(name="apply")
def apply_projects(
    sparql_endpoint: Annotated[
        str,
        typer.Option("--sparql", help="SPARQL store base URL or /query endpoint."),
    ] = "http://localhost:7878",
    sparql_auth_env: Annotated[
        str,
        typer.Option(
            "--sparql-auth-env",
            help=(
                "Env var holding 'user/password' for SPARQL Basic Auth. "
                "With the default, SPARQL_READER_AUTH is preferred when set. "
                "Leave both unset for anonymous reads."
            ),
        ),
    ] = "SPARQL_AUTH",
    query: Annotated[
        Optional[str],
        typer.Option(
            "--query",
            help=(
                "SPARQL query string. Must bind ?repo. "
                "Defaults to all schema:SoftwareSourceCode resources."
            ),
        ),
    ] = None,
    query_file: Annotated[
        Optional[Path],
        typer.Option(
            "--query-file",
            help="Read the SPARQL query from a file instead of --query.",
            exists=True,
        ),
    ] = None,
    group_title: Annotated[
        str,
        typer.Option(
            "--group-title",
            help="Title for the projects.json top-level group.",
        ),
    ] = "Open Pulse SPARQL",
    applier_url: Annotated[
        str,
        typer.Option(
            "--applier",
            help="Applier sidecar base URL.",
        ),
    ] = "http://localhost:1235",
    applier_token_env: Annotated[
        str,
        typer.Option(
            "--applier-token-env",
            help="Env var holding the bearer token for the applier.",
        ),
    ] = "APPLIER_AUTH",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Print the generated projects.json without sending it.",
        ),
    ] = False,
    output: Annotated[
        Optional[Path],
        typer.Option(
            "--output",
            "-o",
            help="Also write the generated projects.json to this path.",
        ),
    ] = None,
) -> None:
    """Query the SPARQL store, build a projects.json, push to the applier.

    Same flow the dashboard UI uses, packaged as a CLI for cron / CI runs.
    Writes the new ``projects.json`` to the Mordred volume and triggers a
    container restart so Mordred picks up the new project list.
    """
    from open_pulse.utils.grimoire.applier_client import (
        DEFAULT_QUERY,
        build_projects_json,
        post_to_applier,
        query_sparql_for_repos,
        resolve_sparql_auth,
    )

    if query is not None and query_file is not None:
        console.print("[red]Pass either --query or --query-file, not both.[/red]")
        raise typer.Exit(code=2)
    if query_file is not None:
        query_text = query_file.read_text(encoding="utf-8")
    elif query is not None:
        query_text = query
    else:
        query_text = DEFAULT_QUERY

    auth = resolve_sparql_auth(sparql_auth_env)

    console.print(f"[bold]Querying[/bold] {sparql_endpoint}")
    repos = query_sparql_for_repos(sparql_endpoint, auth=auth, query=query_text)
    console.print(f"[green]✓[/green] {len(repos)} repo(s) returned")

    payload = build_projects_json(repos, group_title=group_title)

    if output is not None:
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        console.print(f"[green]✓[/green] wrote {output}")

    if dry_run:
        console.print("[yellow]--dry-run: not posting to applier.[/yellow]")
        console.print(json.dumps(payload, indent=2))
        return

    token = os.environ.get(applier_token_env, "")
    if not token:
        console.print(
            f"[red]{applier_token_env} is not set; "
            "use --dry-run to skip the applier or export the token.[/red]"
        )
        raise typer.Exit(code=1)

    console.print(f"[bold]Applying[/bold] to {applier_url}")
    response = post_to_applier(applier_url, token, payload)
    console.print(f"[green]✓[/green] applier response: {response}")
