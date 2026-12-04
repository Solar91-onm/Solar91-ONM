# Movable Assets edit approvals

Site Engineers assigned to a plant can submit quantity changes for parts already in the Movable Assets register. The submitted values remain pending and do not replace the saved counts until an active Assignee or O&M Head approves them. A reviewer can reject a request with a reason. Only one request per plant can be pending at a time; the submitter is notified when it is reviewed.

Site Engineers cannot add or remove shared part columns. Direct quantity edits and part management remain restricted to O&M Heads. An O&M Head must review or reject a pending engineer request before making direct quantity changes. Approval checks that the saved counts still match the request's original values; if they changed, the reviewer must reject the stale request and the engineer can submit a corrected one.

Before deploying, back up staging and apply `database/migrations/062_movable_asset_edit_approvals.sql` after migration 061. Do not run this migration against production without approval. Validate with:

```text
pytest -q tests/test_movable_assets.py
```
