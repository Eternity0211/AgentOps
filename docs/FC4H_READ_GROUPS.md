# Read group development experiment

The [200-case result](FC4H_CONFIRMATION_RESULT.md) recorded eleven domain
errors after the first planning call and before a tool read. The archived
exception class and plan hash cannot distinguish over-wide parallel groups,
duplicate requests, missing calls or other compiler rejections. Do not
assign those failures to one cause or use these cases for tuning.

The [local experiment](../scripts/develop_read_groups.py) runs only with
a mock HTTP transport. It tests whether a structurally valid read plan can
fit the existing budgets by splitting groups. The schema checks that
dependencies reference earlier steps. The graph dispatches groups by
ascending number and runs members of a group concurrently. A dependency
inside one group therefore also needs a barrier.

The candidate preserves group order, walks steps in their original order
within each group, and starts a new group at the width limit or before a
dependent step. It never merges groups. It refuses a dependency pointing
to a later group and leaves already compliant plans unchanged. It records
the original request hash, original and effective proposal hashes, width,
decision and effective group numbers on success. The graph compiles the
result again with the existing registry and budgets before dispatch.
No tool arguments, Evidence, diagnosis or Gate rules change.

## Reproduction

Run `python -m pytest --no-cov tests/unit/test_develop_read_groups.py`.

* One constructed seven-read proposal passes structural validation and
  fails compilation against a width of four. Splitting into four and three
  retains every query. Each group's worst case is 20 seconds. A 39,999 ms
  overall deadline still fails compilation.
* A separate dependency fixture requires groups of one, four, one and one.
  Reverse dependencies, invalid widths, duplicate queries, an unsupported
  write, an out-of-scope service and a missing call remain refused.
* The synthetic graph fixture executes seven reads and two mock model
  calls. The final Gate passes. No real request, execution action or
  assessment on held-out inputs was performed.

The experiment has no production or paid dispatch path. The frozen source
tree remains unchanged. Further development should record categorized
compiler failures before drawing conclusions about frequency or recall.
