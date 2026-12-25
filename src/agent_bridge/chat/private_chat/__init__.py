"""The private chat of `/private`: a model on this PC that may see what no other agent of abc's sees, and put it where the
owner says.

- `server.py`: Ollama, started for the chat alone and stopped after it.
- `does.py`: what the model may do. It reads files, and asks for a change; abc shows the change and makes it after a yes.
- `talk.py`: the conversation. It is in this process's memory and nowhere else: it goes to the window as answers to the
  window's calls, never as an event, so no history, record, trace, guess or Discord has it.
"""

MODEL = "qwen3.5:4b"  # the owner's setting `private_model` names another
