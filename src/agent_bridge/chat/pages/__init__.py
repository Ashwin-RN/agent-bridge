"""`abc page`: web pages and documents read without taking all of them into the conversation.

abc fetches a page (or reads a file of the project), keeps its whole text outside the chat, and gives the agent the
passages that answer what it asked, each with its place, and ways to see the outline or any lines of the rest.

- `command.py`: the command the agent runs in its shell; standard library and `agents/wire.py` only.
- `answer.py`: the one async entry, `answer(args, root=, state_dir=, window=)`, for the window's server.
- `work.py`: the program that reads one page or file, in a process of its own with a deadline.
- `fetch.py`: the guarded fetch (http and https, public addresses only), and Firecrawl as the last resort.
- `extract.py`: HTML, PDF, Word, Markdown and text as clean lines with their headings and pages.
- `store.py`: what is kept per window (SQLite with FTS5), the ranking, and the words of each answer.

This file imports nothing: importing the command must stay cheap.
"""

READ_SECONDS = 60.0  # for reading one page or file, fetch and extraction together
