-- Migration 067: add the reporting grouping for the Site Issues register.
--
-- `issue_group` buckets each equipment type into the categories the CEO's report is read
-- by: Generation Loss, Future Generation Loss, Communication Issue, Irrigation Issue and
-- Non Generation Related Issue.
--
-- This is NOT the escalation taxonomy in app/issues/priority.py. That one sets SLA
-- deadlines and deliberately disagrees with these groups (modules cleaning escalates as
-- low priority but reports as Generation Loss). The two must stay independent: editing
-- priority.py to match these groups would move the deadline on every open issue.
--
-- NULL is a normal value: an ungrouped equipment type still shows in "All categories".
-- The group values themselves are set per equipment type in the work_categories rows,
-- not here, so the grouping stays editable without a deploy.
--
-- Additive, nullable, safe to re-run on a database where the column already exists.
BEGIN;
ALTER TABLE public.work_categories ADD COLUMN IF NOT EXISTS issue_group varchar(60);
COMMIT;
