# Change attribution tables

For a set already in place (`quanti_agg.llm_attr_<name>` exists): add or remove a model
or a window, change the path length, the conversion types, the direct rule, the channels,
the report level or the start of the history. Each heading is a step; the slug in
backticks is the `step` value for progress calls.

Not covered, say so and stop:

- **Renaming a set**, or changing its source: create a new set, then stop the old one
  (SKILL.md, *Stop*).
- **More than 12 months of history** before the day the set was created.

## 1. Read what is in place — `read`

`list_aggregation_views` gives the sets (`quanti_agg.llm_attr_<name>`); several: ask which.

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py --rebuild-query <name>
```

Run the printed query with `execute_query`. It returns one cell, `manifest`: a JSON
string. Write it **as is** to `manifest.json` (copy, do not retype). No row: the set was
created but has never run; ask the user to run the *Aggregation Views* connector first.

Show the manifest as a short table: source, conversions kept, models and windows, path
length, history start, direct rule, channels, report level. Get a yes that it is what
they have today before changing anything.

## 2. The change — `change`

Apply only what the user asks, with the steps of [create.md](create.md):

| Change | How | What happens at the next run |
|---|---|---|
| A model or a window | create.md step 4. The user chooses N. `lookback_days` must stay at least the longest window: raise it with them if needed | The whole history is computed again |
| Path length, conversion types, history start | create.md step 4 | The whole history is computed again |
| Direct rule, channels | create.md step 5, with `--channels` | The whole history is computed again |
| Report level | create.md step 6 | Only the report is rebuilt |

Never change `name` or `created_on`: `created_on` is the day the set was first created,
and the 12 months of history are counted from it. Never change a value the user did not
ask about.

Say it before going further: a change that computes the whole history again **replaces
the numbers of the past** with the new rules, for every day since `history_start`. The
old numbers are not kept.

## 3. Preview — `preview`

First the plan page of the new manifest ([plan.md](plan.md)): the user sees the new
choices and the new model of the tables, and says yes. In its "your choices" part, mark
what changes compared with the manifest of step 1.

Then create.md step 8, over the last 7 full days. Generate the preview once from the manifest
of step 1 and once from the new one, and show the totals before and after, model by
model. The user says yes to the difference.

## 4. Replace — `replace`

create.md step 9. The generator writes `CREATE OR REPLACE PROCEDURE`: the procedure is
replaced, the tables stay until the next run. **`run_daily: true` again**: without it,
Quanti stops running the procedure. Check `push_sources` still lists the 5 tables.

## 5. Run and check — `check`

create.md steps 10 and 11. The `run` check must say the whole history was computed (for
any change but the report level). The report's totals must match the "after" of step 3.
A removed model: its column is gone from the paths table and its rows from the report.
Close the run.
