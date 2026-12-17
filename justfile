set shell := ["bash", "-eu", "-o", "pipefail", "-c"]

# Run the same gates as CI's `python-tests`, `pre-commit-quality-gates`,
# and `shell-script-sanity` jobs in .github/workflows/ci.yml. Matches the
# CI install (uv sync --group dev --group test + pytest-cov) so a green
# run here predicts a green PR.
pre-commit:
    npx markdownlint-cli2 --config .markdownlint.jsonc --fix "**/*.md" "#docs/site/node_modules/**" "#.venv/**" "#.venv-matrix/**"
    uv run --with pre-commit pre-commit run --all-files
    uv sync --group dev --group test
    uv run --with pytest-cov pytest -q --cov=src --cov-report=term-missing --cov-report=xml
    mapfile -t shell_files < <(git ls-files '*.sh'); \
        if [ "${#shell_files[@]}" -eq 0 ]; then \
            echo "No shell scripts found."; \
        elif command -v shellcheck >/dev/null 2>&1; then \
            shellcheck "${shell_files[@]}"; \
        else \
            echo "shellcheck not installed — skipping (CI will still run it). Install: sudo apt-get install -y shellcheck"; \
        fi

# Run pytest across the same Python matrix as CI's `python-tests` job
# (3.11 / 3.12 / 3.13). Each version gets its own venv under
# .venv-matrix/<ver> so the project .venv is left untouched. uv will
# fetch any missing interpreters. Slower than `just pre-commit`; run
# before pushing if you want full CI parity locally.
pre-commit-matrix:
    for v in 3.11 3.12 3.13; do \
        echo "=== Python $v ==="; \
        UV_PROJECT_ENVIRONMENT=".venv-matrix/$v" uv sync --python "$v" --group dev --group test; \
        UV_PROJECT_ENVIRONMENT=".venv-matrix/$v" uv run --python "$v" --with pytest-cov pytest -q --cov=src --cov-report=term-missing; \
    done

# Build the gimie-api sidecar the extractor needs for repository extraction.
# No published ghcr.io/sdsc-ordes/gimie-api tag serves the /gimie/jsonld
# route the current GME calls, so the image is built from the extractor's own
# source (submodule: git submodule update --init src/git-metadata-extractor).
# Afterwards set GIMIE_API_IMAGE to the tag and
# GIMIE_API_URL=http://gme-gimie-api:15400 in infra/.env, then recreate
# gme-gimie-api and git-metadata-extractor.
build-gimie-api tag="gme-gimie-api:0.7.2":
    test -f src/git-metadata-extractor/tools/gimie-api/Dockerfile || \
        { echo "run: git submodule update --init src/git-metadata-extractor" >&2; exit 1; }
    docker build -t "{{tag}}" src/git-metadata-extractor/tools/gimie-api

# Re-render the grimoire setup.cfg (after editing
# data/grimoirelab/projects-conf/projects.json or any GRIMOIRE_* /
# OPENSEARCH_* / SORTINGHAT_* var in .env), then restart mordred so it
# picks up the new config. The init container is one-shot — `Exited (0)`
# is its normal resting state; --force-recreate triggers a fresh render.
# The live projects.json is NOT touched (the committed one is only a seed).
# Project name + directory must match how the stack was launched (compose
# files are written relative to infra/open-pulse-stack), otherwise compose
# creates a second project with bind mounts pointing at non-existent paths.
regen-grimoire-config:
    docker compose --project-name "${COMPOSE_PROJECT_NAME:-open-pulse-stack}" \
        --project-directory "$PWD/infra/open-pulse-stack" \
        -f infra/open-pulse-stack/docker-compose.grimoirelab.yml \
        --env-file infra/.env \
        up -d --force-recreate --no-deps prepare-grimoire-config
    docker restart "${MORDRED_CONTAINER_NAME:-open-pulse-mordred}"
