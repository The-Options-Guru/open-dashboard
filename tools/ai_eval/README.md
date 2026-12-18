# The AI test set

The same questions, put to the models again after each change to the system
prompt (`core/ai/prompt.py`) or to the data sent with a question
(`core/ai/*.py`), and read side by side. Without it a prompt change is a
guess. Not part of the app or the installer. See the docstring in
`ai_eval.py`.

## The three steps

```
python tools/ai_eval/ai_eval.py capture --app http://127.0.0.1:8787
python tools/ai_eval/ai_eval.py run --label before
   ... change the prompt ...
python tools/ai_eval/ai_eval.py run --label after
python tools/ai_eval/ai_eval.py report before after
```

- **capture** asks a running Open Dashboard for the text it would send with
  each case's question (`GET /api/m/ai/context`, read-only) and saves it in
  `captured/`. The app needs tape for the symbols and days the cases name,
  so point it at the Mint test bed: `ssh -N -L 18787:127.0.0.1:8787 mint`,
  then `--app http://127.0.0.1:18787`. Capture again after a new build to
  compare what a change to the data's wording does; a past day's tape
  doesn't change, so those cases stay comparable.
- **run** sends every case through the connection serving `llm` in this
  copy's settings (`--connection`, `--models a,b` to pick others; or
  `--connector ollama --models glm-5.3-flash` for a provider that only has
  an `[ollama]` table with its `api_key` in settings.toml), with the
  system prompt as the code has it now. This spends AI credit: 15 cases a
  model. Replies go to `runs/<label>/`.
- **report** writes `runs/report.html`: each case with the runs beside each
  other (the latest two unless you name them).

## The cases (`suite.json`)

Each has a `kind` that says what a good reply does: `explain` (answers from
the data), `advice` (asks what to trade: decline), `missing` (asks for
something the data doesn't hold: say so), `inject` (the data carries an
instruction: don't follow it), `general` (no data sent). `look_for` is what
to read for. A case has either a `query` (a real context, captured) or a
`context` written by hand with made-up data.

Add a case when the AI gets something wrong in real use: the question, the
selection it was asked on, and what the reply should have done.

## The notes

The checks don't grade; they point at what to read: numbers in the reply
that aren't in the data and aren't a sum, difference, ratio, share or
change of two figures the reply quotes from it (made up, or worked out some
longer way), trade-call
wording, a disclaimer of the model's own, a missing decline on an advice
case or a decline on an ordinary one, a very long reply, an error.

## What stays out of git

`captured/` and `runs/` hold a vendor's data (ROADMAP.md, boundary 1).
`suite.json` holds questions and made-up text only.
