# Fixtures

Synthetic, original copy written for tests. Safe to commit and reuse.

| File | Purpose |
| --- | --- |
| `skincare_30s.txt` | Canonical fixture: five first-person ingredient lines -> five 5 s slots + 2 s montage + 3 s end card = 30.000 s. Used only by `reelgen demo`. |
| `booking_reminder.txt` | Unrelated multi-beat script (the HLD example). Must not produce skincare visuals or copy. |
| `one_sentence.txt` | Single exact sentence, no art/audio/CTA supplied. |
| `notes_clinic.md` | Notes mode with a name, a date and figures, and no CTA. |

Fixture copy is never injected into live jobs: jobs only ever speak the content they were given.
