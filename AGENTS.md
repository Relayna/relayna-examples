# Relayna Examples

Keep each example runnable from a fresh checkout. Change the command,
expected result and matching guide together. Use synthetic inputs and
read credentials from local files.

- `submit_task.py` calls Gateway or the SDK. The reference service echoes
  the input. After a timeout, check the original task before resubmitting.
  Each invocation creates a new ID.
- `worker/run.py` and the Cell workload share `worker/text_agent.py`.
  Keep stdout machine-readable. Send diagnostics to stderr.

## Verify

From the repository root with Python 3.13, run the client help and the
handler without a stack.

```sh
python3 -m compileall -q submit_task.py worker
python3 submit_task.py --help
printf '%s\n' '{"text":"Relayna makes work visible"}' | python3 worker/text_agent.py
```

Expect four words and 26 characters. For integration changes, follow
the [local setup](docs/local-stack.md) and verify the task ID, terminal
status and result. Use the [Cell guide](docs/cell.md) for image changes.

## Tstack skills

Use these [repository skills](.agents/README.md) when the user explicitly
requests a workflow. Read the matching `.agents/skills/<name>/SKILL.md`
before acting. For example, for `$file-pr` read
[the PR instructions](.agents/skills/file-pr/SKILL.md) and honor a request
for a draft.

- Use `$catch-up` to reassess earlier work, `$modernize` to update an aging
  PR, or `$takeover` to continue someone else's work with credit.
- Use `$file-pr` to open a PR, `$leaving-pr-comments` to format authorized
  comments, and `$babysit-pr` to follow checks and reviews.
- Use `$full-stop` to prepare a PR for human merge. Use `$full-send` only
  when the user explicitly authorizes merging.

Keep this repository's verification and approval requirements in force.
A skill cannot grant permission to publish, close, force-push or merge.
