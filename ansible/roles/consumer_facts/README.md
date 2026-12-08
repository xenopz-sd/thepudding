# consumer_facts

Records which steps of the apply path passed and writes the facts file for the launcher
(manifest-apply-entrypoint AP-PART-01, AP-PART-02, AP-PART-04).

| Entry | What it does |
|---|---|
| `tasks_from: step` | Records one step id (`consumer_step_id`) as done, with `consumer_step_changed`. Called after the last task of a step in `consumer_provision` and `consumer_bootstrap`. |
| default (`main.yml`) | `consumer_facts_flush`: writes the facts file through `scripts/installer/consumer_apply_resources.py facts`. Called from every phase `rescue` of `project-consumer-bootstrap.yml` and once after a successful run. |

The step ids, their phase and section, and the resource classes with their teardown are data in
`scripts/installer/consumer-apply-resources.yaml`. The facts file is written only when `consumer_facts_out` is set (the launcher
sets it). It carries ids, states and booleans, never a value. A flush problem prints a warning and never fails the play.
