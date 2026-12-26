# 1.7.0

Claude can now read and change all of Anki's deck options and study preferences, for example the maximum answer time, limits for one deck or only for today, display order, FSRS and easy days. Settings that affect existing cards need your explicit confirmation, and cards are never rescheduled by default.

Fixes: a refused change with "only this deck" no longer leaves a new preset behind; values that Anki does not accept are refused instead of reported as saved; switching FSRS now calculates the memory states of your cards; answer times are limited by the deck's own setting instead of always one minute.

Also new: study statistics (time, reviews and sessions per deck and day).
