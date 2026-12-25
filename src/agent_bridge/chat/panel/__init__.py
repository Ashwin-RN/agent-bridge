"""One question to several free models of different makers at the same time: `/ask` in abc's window, `abc ask` in a shell.

`asking.py` finds the models, asks them and lays their answers out; `command.py` is `abc ask`. The window's side, with the
question to the owner before an agent asks, is in `tools/calls.py`, beside that of `abc tool` and `abc key`.

The answers stay apart, each under its model's name: abc takes no vote and writes no answer of its own from them. Models that
are both wrong often say the same wrong thing (arXiv 2506.07962), and an answer merged from several was found worse than a good
one picked from them (arXiv 2603.20324)."""
