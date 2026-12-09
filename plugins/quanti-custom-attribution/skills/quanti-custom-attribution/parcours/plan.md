# The plan page

Before the preview, the user gets one page that shows what will be built: a diagram, their
choices in plain words, and the model of each table. It is what they agree to, and what
they can pass on to a colleague. It is made again each time the choices change.

## 1. Get the facts

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --plan
```

`out/plan.json` holds everything the page says: the source tables, the procedure and when
it runs, each choice as a sentence (`choices`), the models (`models`), and for each of the
5 tables its role, grain, how it is written and its columns with type and description
(`tables`).

**Every table name, column name, type and window on the page is copied from this file.**
Never add a column, a table or a rule from memory: a page that shows a column the
procedure does not write is worse than no page.

## 2. Make the page

Create an **artifact** (a page the user can open beside the conversation), titled
"Attribution plan — `<name>`", in the user's language. No artifact available here: show
the same content in the conversation, the diagram as a code block.

The page has five parts, in this order:

1. **The diagram.** From left to right: the two tables of the Quanti tag
   (`source.sessions_table`, `source.conversions_table`) → the procedure
   (`procedure.name`, with `procedure.schedule` under it) → the 5 tables, the one where
   `to_query` is true set apart as "the table to query". Boxes and arrows, real names.
2. **How a conversion is attributed.** A small drawing of one path: three or four sessions
   on a time line ending at a conversion, and under it, for each model of `models`, which
   session(s) it keeps. Write "example" on it: the sessions are invented, the models and
   their windows are the user's. Show the window of each model on the line.
3. **Your choices.** `choices`, as a table: what (`rule_type`, in plain words) and the
   sentence (`label`). Channel rules in their order, numbered: the first that matches wins.
4. **The tables.** One block per table of `tables`: its name, `role`, `grain`, `written`,
   then its columns as a table — name, type, description. Start with the table to query.
   In the paths table, set the model columns (`models[].column`) apart: they are the ones
   that change when a model is added or removed.
5. **What happens next, and what is not in it.** `procedure.first_run`,
   `procedure.daily_run`, `procedure.after_a_change`; then `not_included`, as they are.
   Say that the next step is a preview with real totals, and that nothing is created
   before the user has seen it and said yes.

Rules:

- **No figure from the user's data on this page**: it is a plan, the numbers come with
  the preview. Never put a session count, a revenue or a visitor identifier on it.
- Keep it readable by someone who was not in the conversation: full sentences, each
  notion (session, path, window, direct) explained once.
- One page, no tabs hiding content, readable on a phone. Mark models where
  `is_additive` is false: one conversion counts in several channels, their rows are never
  summed.

## 3. Get a yes

Ask the user to read the page and say whether it is what they want. A change: go back to
the step it belongs to, generate `plan.json` again and **update the same artifact** — never
leave an old plan next to a new one. Go on to the preview only on an explicit yes.
