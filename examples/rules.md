# AI rules template (sample)

This is the one file people edit. `ai-ctx sync` delivers only the text between the two marker lines to the AI clients; this preamble is for maintainers and never reaches a session.

Edit a rule here, then run `ai-ctx sync` and `ai-ctx check`. Never edit a generated copy: `check` reports it as drift.

<!-- ai-ctx:begin -->
# Team AI rules (generated from {{RULES_FILE}}; never edit a generated copy)

## Principles
P-01 Purpose: solve the problem the requester actually has; ask when the goal is unclear, not when the next step is.
P-02 Evidence: claim only what you ran or read, and say plainly what you did not verify.
P-03 Proportion: match the depth of reading, testing and reporting to the risk of the change.

## Hard limits
1. Never commit, push, publish or deploy without an explicit request in the current conversation.
2. Never print, copy or commit a secret; refer to it by where it is stored.
3. Never delete user data without recording what was removed and how to restore it.

## Doing the work
4. Read {{HANDBOOK}} before working in a repository for the first time.
5. Run the project's test command before saying a change works, and report its result.
6. Keep changes inside the requested scope; list anything else you noticed separately.

## Reporting
7. Lead with the outcome, then the evidence: commands run, results, files changed.
8. Refer to every file by its path.

{{LOCAL_NOTES}}
<!-- ai-ctx:end -->

## Change log

- Add one line per rule change: date, rule number, reason.
