# Memory, knowledge, and search

Memory, knowledge, and search let Float carry facts, preferences, project notes, and uploaded material between conversations. Memory is a specific item a user wants to keep. Knowledge is the wider library, and retrieval finds material that may help with the current question.

## Ask what Float remembers

Ask the whole question, including the person and project when both matter. Chat and the `recall` tool can find current notes and document passages by their words, by similarity or through eligible local graph relationships. Float groups matches from the same source and returns a reference the model can follow. Asking “What do you remember?” gives a short selection of recent eligible notes with excerpts. A question about a specific item searches for that item. To reopen a hit, use its key or document ID in the same tool, for example `recall(query="memory_key:project-status")` or `recall(query="knowledge_id:project-notes")`.

In **Settings → Workspace & Tools**, turn on **Require approval for recall** to review tool reads and the sources Float finds automatically for a message. When a message has sources, you can include them, send without them, or cancel and keep the draft. With no sources, the message goes through. This preference starts off on new profiles. An explicit global Review all setting still applies to tool calls.

## Manage a memory

Open **Knowledge → Memory** to add a plain-text or JSON value, find an item by key or value, and edit it. Choose **Keep indefinitely**, **Review periodically**, or **Expire on a date**. Editing the wording preserves the existing review and expiry dates. Under **Filters**, choose **Review due** to find items that need attention.

Select a memory to see its current value. **Index for recall** adds an eligible memory to semantic search. **Exclude from chat** keeps the indexed item available for management while omitting it from automatic recall. **Archive** hides the item from active use. To restore it, enable **Show archived**, open the item and choose **Unarchive**. Float attempts to restore its previous indexing under the current privacy settings. A restoration warning means the item is active but its search index still needs attention.

## Connect a note to the people and things it describes

A saved memory has a key you can use to open its wording. You can see the note as a node in the Memory graph view. People, organizations, and programs can also have their own nodes in the stored graph. A relationship between them (a *claim*) can cite the version of the note that supports it. This lets a search for a person or relationship lead back to the same wording you could find by searching the text.

Suppose you save “As of September 2026, Kai is on leave from XYZ to attend UBC MDS” with the key `job-leave-sept`. Kai and XYZ are the two ends of an **Employment** relationship. **On leave** describes its state. September is when the note says that state was true. The start of the leave is still unknown.

| Evidence | Relationship | State in that observation |
| --- | --- | --- |
| May note saying Kai works at XYZ | Kai → Employment → XYZ | Active as of May |
| September note saying Kai is on leave from XYZ | Kai → Employment → XYZ | On leave as of September |

The two observations can share the same people and organizations while each keeps its own source and date. A correction to the September wording uses the September key. “I started at XYZ in January 2022” dates the job. “I’ve been on leave since January 2022” dates the leave. A statement about how Kai feels about the job belongs in Kai’s own words, with attribution if it becomes a separate claim. If the only detail you have is “XYZ is my employer,” the person and employer are enough.

An agent can save the wording and a supported claim together with `remember`, or attach the claim later with `graph.update` using the note’s exact key. Each claim records which note supports it and which people or things participate. One note can support several claims without having to keep a list of people in the note itself. On the owner’s device, a local agent can take the key from a recall result and ask which claims cite that version of the note. For example, `graph.query` with `{"memory_key":"job-leave-sept"}` can return the employment claim. Following XYZ’s participant ID then finds other claims about that employer. A plain note can have an empty list of claims.

## Inspect original wording and corrections

Open **Source wording history** in a memory’s details to see locally retained versions, newest first. For an older memory, a version labeled **Previous stored value** comes from the value Float already had when history recording began. New versions capture edits as entered. Source history is device-local and encrypted on disk. Secret wording stays hidden.

Under **Filters → Memory history**, the retention setting controls how long versions stay on this device. The default is **Until I delete them**. An explicitly saved policy stays in effect. Finite periods include three and five years. Shortening the period clears versions beyond that age. You can also turn history off. You can delete one version or a memory’s entire history while keeping its current value. Deleting the memory itself also removes its wording history.

To investigate a discrepancy, search for a phrase in **Source wording history** on a specific memory, or search across memories under **Filters → Memory history**. Results identify the memory key and distinguish a private wording version from a superseded observation. A committed relationship can link two separately saved sources. Searching from the newer source can find its reviewed predecessor.

Automatic chat recall uses current sources. To investigate earlier wording on the owner's device, ask the question in Chat. The recall tool can route that question to retained wording. The same approval preference applies to this read. The private answer appears in the current tab, and the saved chat records a notice.

## Review the working graph

Open **Review memories** in the Memory toolbar and choose **Check memories**. The queue opens in a dialog. A chat message can link to it with `[Review memories](/knowledge?tab=memory&review=consolidation)`. Following the link keeps the conversation and its draft in place. A bookmarked link opens the dialog on the Memory page.

Float checks eligible sources in batches for matching content, missing tags it can infer from the source, and items due for review. It skips protected, secret, archived and recall-excluded items. The job saves its place, can resume after a backend restart, and waits when it has suggestions for you. The **Background work** card in Agent Console then offers **Review memories**. You can leave that request there until you're ready.

Open a suggestion’s source key to inspect the current value and its retained wording. **Accept** adds a reviewed link, tag, or follow-up flag to the working graph. **Dismiss** records that decision. The original memories keep their own keys, values and histories. Use **Working graph** to find accepted relationships by tag or source key, and **Return to review** to reconsider a decision. After you clear the queue, Float checks again until it completes a pass with no outstanding suggestions or reaches its budget. Activity records the job’s progress.

After a completed pass, use **Check memories** again to examine newly added notes. An accepted review date can wake a completed job when the backend next runs. The scan’s accepted decisions appear in the Memory graph view. If you want a specific missing claim available in `graph.query`, ask the agent to check the source wording and attach the relationship to its exact key.

## When a fact changes over time

A dated employment note and a later enrollment note can both be true. Float can propose a change to the job’s status when a source actually says the person went on leave. Enrollment, primary activity and the reason for leave each need their own supporting wording. The review dialog shows the earlier and later observations with links to their evidence. A date reported only as a month stays month-specific.

While a replacement waits for review, chat continues to use the last accepted source. Once you accept the employment change, automatic recall uses the leave note, including for questions about an earlier month. Answering a historical question can then require an intentional search of the earlier evidence. Dates described as **recorded** indicate when Float saved that wording. A separate program end-date source can schedule a review. When it comes due, the job requests another look. Graduation, return to work and deletion each require separate evidence or action.

Consolidation recognizes supported forms of dated wording and structured JSON memories. Ambiguous prose may produce no proposal. For a custom relationship you can save an ordinary JSON memory with `subject`, `relation`, `target`, `value` and `as_of`. In a later observation, `supersedes: true` explicitly proposes replacing the previous value for that same subject, relationship and target.

## See what chat recalled

Local chat and the `recall` tool search memory-backed graph claims alongside ordinary text and vector results. For example, a project named **Tern Lantern** can link to the saved note “The amber case is in drawer four.” Asking about Tern Lantern can find that wording even if the note never mentions the project. Open the retrieved source to see its memory key. A graph match and a text match for the same note occupy one result slot.

Saving a memory with a graph claim links the claim to that version of the source. A graph editor can also explicitly link a claim to an existing memory key. Correcting the wording or reusing a deleted key retires the old association from ordinary recall. Saving the claim against the corrected source renews it. Local automatic chat also respects **Index for recall** and the available source slots. Standalone graph claims remain available for deliberate inspection with `graph.query`.

When local chat retrieves two current sources that you accepted as an exact duplicate, Float keeps the higher-ranked source. The next relevant source can take the free slot. Returning the link to review restores the ordinary ranking. Suggested tags and similar-wording links remain available to browse in the working graph.

On the owning device, local recall can follow one accepted dated relationship to a supporting note. For example, a job-leave note can lead to the program's end-date note even when the question names only the employer. Automatic chat uses an indexed, eligible current note within the configured source limit. Its source key appears alongside its wording. Reopening the decision withdraws the link. Each note still has to pass the visibility checks on the next lookup.

When a model needs to verify a claim, it can reopen a memory with `recall(query="memory_key:<key>")` or a document with `recall(query="knowledge_id:<id>")`. Copy the exact key or ID from the returned `source_ref`. Use `read_file` for file paths returned by a workspace listing. It can ask the same tool for earlier wording on the owner’s device. Similar key suggestions have their own resolved keys, and an unavailable search index is reported separately from a successful search with no matches.

To inspect a hit's graph evidence, pass its `source_ref.key` to `graph.query` as `memory_key` on the owning device. Follow a returned participant ID to explore other relationships.

Chat uses retrieval settings, source eligibility, and relevance to select snippets for a turn. Inspect a reply’s retrieved sources when its context surprises you. A search failure is reported separately from a completed lookup with no selected snippets. The [API reference](../api_reference.md) and [data directory guide](../data_directory.md) describe these interfaces and where Float stores local state.
