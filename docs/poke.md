# Poke

Poke holds short requests for attention and retained proposals across LLM
sessions: it registers what is out of the operator's sight, so that the
operator sees it. Capcom exposes it beside Pouch and Inflight. Each item has a stable
URL, including after completion: `/tjai/poke/<entry_id>/` opens that item in
Capcom. References to a poke use its complete clickable item URL.

## Content

One issue has one record. A meaningful title is followed by two to four
sentences explaining the situation, why it matters, and the exact question or
recommended action. Aim for 30–60 words, limited to 100 words and 900 characters;
supporting evidence belongs in links. Each item names a responsible session or
person. Collaborator requests retain their authorship and confer no operator
approval.

Needs you contains current decisions and reviews. Keep contains retained
proposals. Deferred items return on their selected date. Approval stays visible
until an owner picks it up into a linked Inflight activity. Done and dismissed
records leave the live list but retain their URLs and version history.
Cancel discards unsaved form edits and returns to the saved item, or to the
list when adding a new item.

Press Return in Response or choose **Comment** to add a dated comment.
Comments appear in order on the card and leave the decision, group and
return date unchanged. Choose **Approve** explicitly to approve. The other
action buttons still take an optional response with the action.

## Keep maintenance

Keep is ordered oldest first and shows time retained, plus entries and exits
over the last seven days. When adding to Keep, review the oldest item and existing related items:
merge duplicates, promote actionable proposals, and close completed or
superseded proposals. Seek an explicit decision before abandoning a still
useful proposal. Routine edits do not reset an item's age. Nothing expires or
is approved automatically. No reminder agent or outgoing notification stream
is installed.

## Shared access

`get_pokes` reads the list or one item. `get_pokes(summary_only=True)` is the
session-start read: one line per item with its group, title, owner and item
URL, attention first. An item is read in full before a session acts on it or
explains it. `save_poke` creates or updates one item;
updates require its current `modified_ts`. `poke_action` with `action="comment"`
appends the nonempty `answer` to `comments` with its source and timestamp.
The other actions promote, retain, defer, approve, pick up, complete, dismiss
or reopen an item. Actions
also require the current revision, so concurrent sessions cannot overwrite
another decision. An LLM recording approval cites the original human dialog
entry; a peer delivery does not qualify. Pickup requires a real open Inflight
activity. The browser and MCP use the same functions in `tjai_app/poke.py`.

Records are ordinary versioned memory entries with `data.poke` metadata.
Creation is serialized by the readable identifier; updates hold the entry's
row lock and use the existing versioned entry writer. Authenticated reads do
not mark items resolved or rewrite state.

The records have no table of their own. A partial index, `idx_entries_poke`,
holds them alone. Its condition is the filter every Poke read applies
(`poke._query()`), so the attention count on Capcom's 20-second feed poll, the
list and the lookup are index reads, not scans of `entries`. A change to that
filter is made in the index's condition too.

## Session practice

A matter in active dialog with the operator is never added to Poke; it stays
in that dialog (Torre Wenaus, 2026-12-08: "do not add to poke things we are in
active dialog on. ever. poke is for you to register things out of my sight so
i will see them.").

Read relevant open pokes before creating one. Maintain the current explanation
instead of accumulating progress reports. An item needing the operator's
attention is mentioned with a short explanation and its item URL. Read receipt
is not completion. Once work starts, link its Inflight activity and remove the
poke from the attention list through pickup. General work tracking remains in
Inflight; Pouch carries deliverables. Existing authorization remains sufficient:
routine authorized work does not acquire an additional approval requirement.
Capture material unresolved decisions and proposals; routine communication and
bulk lists of speculative ideas do not belong in Poke.
