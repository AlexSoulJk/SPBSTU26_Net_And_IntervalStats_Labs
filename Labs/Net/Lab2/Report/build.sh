#!/usr/bin/env bash
# Build the complete LaTeX project; experiments are run separately from the IDE.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if command -v xelatex >/dev/null 2>&1; then
    engine=xelatex
elif command -v xelatex.exe >/dev/null 2>&1; then
    engine=xelatex.exe
else
    printf '%s\n' 'XeLaTeX not found. Install TeX Live or MiKTeX and add it to PATH.' >&2
    exit 127
fi

for pass in 1 2; do
    printf 'Building report: pass %s/2\n' "$pass"
    if ! "$engine" -no-shell-escape -interaction=nonstopmode -halt-on-error \
        -file-line-error main.tex >build.log 2>&1; then
        cat build.log >&2
        exit 1
    fi
done
printf 'Built: %s/main.pdf\n' "$PWD"
