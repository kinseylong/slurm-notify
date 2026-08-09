"""Cheerful notification copy, cycled so you rarely see the same line twice."""

from __future__ import annotations

import json
import random
from pathlib import Path

# Each entry is (emoji_run, headline).
SUCCESS = [
    ("🎉✨🏁", "Your job crossed the finish line!"),
    ("🥳💫✅", "All done — and it nailed it!"),
    ("🔬🎊🌟", "Science delivered!"),
    ("💖🎈👏", "Job complete, no notes!"),
    ("🎬✨🌈", "That's a wrap — beautifully done!"),
    ("🖥️💚🎉", "Success! The cluster says you're welcome."),
    ("🚀⭐🎯", "Mission accomplished!"),
    ("😄🌸✅", "Finished, and it looks great!"),
    ("📊🎁✨", "Your results are ready and waiting!"),
    ("🧼🌟😊", "Clean run, happy ending!"),
    ("💥🎉👌", "Boom — done and dusted!"),
    ("☀️🙌✨", "The compute gods smiled on you."),
    ("📚🥂💫", "Another one in the books!"),
    ("🎀😌✅", "Wrapped up with zero drama!"),
    ("🍰🔥🎉", "Fresh results, hot out of the queue!"),
    ("☕🌷✨", "Done! Go take a well-earned break."),
    ("🐢💨🏆", "Slow and steady — and it won!"),
    ("🌻🎵💚", "Finished on a high note!"),
]

FAILED = [
    ("💔🩹", "Oof — this one didn't make it."),
    ("🚧😖", "Hit a snag partway through!"),
    ("🫤🍂", "It stumbled before the finish."),
    ("🌀😅", "Something went sideways."),
    ("💪🌈", "Not this time — but we'll get it!"),
    ("🛠️💛", "Crashed, but you've got this."),
    ("📜🔍", "Errored out — logs are below!"),
    ("🐣💫", "A little wobble happened."),
]

TIMEOUT = [
    ("⏰😵", "Ran out of time!"),
    ("⌛🫠", "The clock beat it to the finish."),
    ("🏃💨", "So close — time limit hit!"),
    ("🕰️🌙", "Time's up before it wrapped."),
    ("⏳💛", "Needed a longer leash on the clock."),
]

OOM = [
    ("🍽️💾", "Ran out of memory — it got hungry!"),
    ("🐘😰", "Too big for the memory it was given."),
    ("💾🫨", "Memory limit reached, sadly."),
    ("🥞📈", "It piled up more RAM than it had."),
    ("🧠💥", "Out of memory — feed it more next time!"),
]

CANCELLED = [
    ("✋🌼", "Cancelled, as requested."),
    ("🛑😌", "Stopped early — all good."),
    ("🌸👋", "This one was called off."),
    ("⏹️💫", "Halted before it finished."),
]

NODE_FAIL = [
    ("🖥️💤", "A node let us down."),
    ("⚡😵‍💫", "Hardware hiccup interrupted the run."),
    ("🔌🫤", "The node dropped out mid-job."),
]

OTHER = [
    ("🤔✨", "Finished in an unusual state."),
    ("🎭💫", "Wrapped up — but not the usual way."),
    ("🔎🌟", "Done, with something worth a look."),
]

MIXED = [
    ("🎭🌈", "A mixed bag — some made it, some didn't!"),
    ("🍀😅", "Partly triumphant, partly not."),
    ("⚖️✨", "Some tasks celebrated, some stumbled."),
]

SIGN_OFFS = [
    "— your friendly neighborhood cluster 🤖💌",
    "— sent with love from the cluster 💚",
    "— the queue, reporting in ✨",
    "— happy-slurm-notify, at your service 🎀",
    "— beep boop, happy computing! 🤖🎈",
    "— with cheer from the compute nodes 🌟",
    "— your jobs are in good hands 🫶",
]

_BANKS = {
    "success": SUCCESS,
    "failed": FAILED,
    "timeout": TIMEOUT,
    "oom": OOM,
    "cancelled": CANCELLED,
    "node_fail": NODE_FAIL,
    "mixed": MIXED,
    "other": OTHER,
    "sign_off": SIGN_OFFS,
}


class Bag:
    """Shuffle-bag picker: exhausts a shuffled list before reshuffling.

    Keeps the sequence varied rather than merely random, and persists across
    processes so consecutive notifications from separate jobs still differ.
    """

    def __init__(self, path: Path | None = None):
        self.path = path
        self._state = {}
        if path and path.exists():
            try:
                self._state = json.loads(path.read_text())
            except (OSError, ValueError):
                self._state = {}

    def pick(self, bank: str):
        items = _BANKS[bank]
        order = self._state.get(bank) or []
        # Drop stale indices if the bank changed size between versions.
        order = [i for i in order if i < len(items)]
        if not order:
            order = list(range(len(items)))
            random.shuffle(order)
        idx = order.pop()
        self._state[bank] = order
        return items[idx]

    def save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._state))
        except OSError:
            pass


def pick_copy(category: str, bag: Bag) -> dict:
    """Return the emoji/headline/sign-off trio for an outcome category."""
    emoji, headline = bag.pick(category if category in _BANKS else "other")
    return {"emoji": emoji, "headline": headline, "sign_off": bag.pick("sign_off")}
