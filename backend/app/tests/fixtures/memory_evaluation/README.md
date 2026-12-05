# Synthetic memory regression fixtures

These packs contain authored fictional facts, not exported user notes, settings,
conversations, or model responses.

- `personal_distinctions.json` uses thirteen fictional craft, fieldwork, museum,
  observatory and logbook notes. Nine queries cover near-neighbor distinctions,
  a corrected revision, an archived note, a general question and an unrelated
  question. It replaces a private preference corpus without publishing it.
- `temporal_memory_holdout/` contains the existing fictional Rowan/Robin,
  Mira/Leon, Ada/Asha and Jordan scenarios and their original scoring rubrics.
  The controls distinguish current evidence from historical evidence and test
  the handling of an earlier wording.

`memory_eval_support.py` preserves the original scoring gates. Its Git and HTTP
helpers are called only by explicitly opted-in capture/live tests. Normal tests
use temporary stores and mocked generation; no notebook directory is required.
