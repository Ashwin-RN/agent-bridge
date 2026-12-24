"""Discord, played on this machine: its Gateway and its API on one local port, one server of the owner's with one
channel. It keeps what it was sent, and does what the owner would do on the phone."""

import asyncio
import base64
import hashlib
import json
import struct
import time

OWNER, BOT, CHANNEL, TOKEN = "100000000000000001", "100000000000000002", "100000000000000003", "the-bots-own-key-1234567890"


class PlayedDiscord:
    def __init__(self, *, beat=30.0, owner=OWNER, servers=1):
        self.beat, self.server_owner, self.servers = beat, owner, servers
        self.asked = []  # each request: (method, path, body)
        self.files = []
        self.heard = []  # each thing said on the Gateway
        self.messages = {}  # by id: the message as it stands
        self.gone = []
        self.threads = {}
        self.answers = []  # (status, body) for the next requests, before they are played
        self.close_with = None  # a close code in place of READY
        self.ids, self.seq = 10**18, 0
        self.lines = []  # the open Gateway connections
        self.told = []  # the events of this Gateway session, for a resume
        self.resumes = True
        self.left_with = None  # the code the last connection was closed with
        self.says_it_again = False  # what is asked for is told on the Gateway as well, after it
        self.hangs = False
        self.hangs_on = None  # once a message holds these words, nothing is answered
        self.elsewhere = "wss://elsewhere.example"  # where it says a session is gone on with
        self.cuts = 0  # answers that break off in the middle
        self.cut_paths = []  # the next answer to a path that ends so does too
        self.slow = {}  # seconds an answer to a path that ends so takes, once the thing is done
        self.mute = 0  # connections it says nothing on
        self.untold = 0  # servers it does not tell of
        self.at_once = None  # (words, message): the owner writes that message before abc hears that its words are there

    async def __aenter__(self):
        self.made = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        port = self.made.sockets[0].getsockname()[1]
        self.api, self.gateway = f"http://127.0.0.1:{port}/api", f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *_):
        self.drop()
        self.made.close()

    def id(self):
        self.ids += 1
        return str(self.ids)

    # --- the wire ---

    async def _serve(self, reader, writer):
        try:
            line, *heads = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            heads = {k.lower(): v.strip() for k, _, v in (h.partition(":") for h in heads)}
            method, path, _ = line.split(" ")
            if "upgrade" in heads:
                await self._talk(reader, writer, heads["sec-websocket-key"])
                return
            body = await reader.readexactly(int(heads.get("content-length", 0)))
            status, said = self._answer(method, path.removeprefix("/api"), heads, body)
            self.hangs = self.hangs or bool(self.hangs_on) and any(self.hangs_on in m["content"] for m in self.messages.values())
            if self.hangs:
                await asyncio.sleep(30)  # it has it, and never says so
            await asyncio.sleep(next((wait for end, wait in self.slow.items() if path.endswith(end)), 0))
            for end in [end for end in self.cut_paths if path.endswith(end)]:
                self.cut_paths.remove(end)
                self.cuts += 1
            out = json.dumps(said).encode() if said is not None else b""
            size, self.cuts = len(out) + (50 if self.cuts else 0), max(0, self.cuts - 1)
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: {size}\r\nConnection: close\r\n\r\n".encode() + out)
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def _talk(self, reader, writer, key):
        proof = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        writer.write(f"HTTP/1.1 101 X\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {proof}\r\n\r\n".encode())
        if self.mute:
            self.mute -= 1
        else:
            self._put(writer, {"op": 10, "d": {"heartbeat_interval": self.beat * 1000}})
        while True:
            first, second = await reader.readexactly(2)
            size = second & 0x7F
            if size > 125:
                size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8), "big")
            mask = await reader.readexactly(4)
            raw = text = bytes(b ^ mask[n % 4] for n, b in enumerate(await reader.readexactly(size)))
            if first & 0x0F == 8:
                self.left_with = struct.unpack(">H", raw[:2])[0]
                return
            said = json.loads(text)
            self.heard.append(said)
            if said["op"] == 1:
                self._put(writer, {"op": 11})
            elif said["op"] == 2:
                if self.close_with or said["d"]["token"] != TOKEN:
                    writer.write(b"\x88\x02" + struct.pack(">H", self.close_with or 4004))
                    await writer.drain()
                    return
                self.told, self.seq = [], 0
                self.lines.append(writer)
                self.tell("READY", {"session_id": "g1", "resume_gateway_url": self.elsewhere,
                                    "user": {"id": BOT, "username": "abc-bot"}, "guilds": [{"id": str(n)} for n in range(self.servers)]})
                for n in range(self.servers - self.untold):
                    self.tell("GUILD_CREATE", {"id": str(n), "name": f"server {n}", "owner_id": self.server_owner, "member_count": 2,
                                               "channels": [{"id": "9", "type": 2, "position": 0},
                                                            {"id": CHANNEL, "type": 0, "position": 1}]})
            elif said["op"] == 6:
                if not self.resumes:
                    self._put(writer, {"op": 9, "d": False})
                    continue
                self.lines.append(writer)
                for event in [e for e in self.told if e["s"] > said["d"]["seq"]]:
                    self._put(writer, event)
                self.tell("RESUMED", {})

    @staticmethod
    def _put(writer, what):
        body = json.dumps(what).encode()
        size = len(body)
        writer.write(b"\x81" + (bytes([size]) if size < 126 else b"\x7e" + struct.pack(">H", size)) + body)

    def tell(self, name, data):
        """An event, to whoever is connected; kept for one that comes back."""
        self.seq += 1
        event = {"op": 0, "t": name, "s": self.seq, "d": data}
        self.told.append(event)
        for line in self.lines:
            self._put(line, event)

    def drop(self):
        """Every connection is lost, with no word."""
        for line in self.lines:
            line.transport.abort()
        self.lines.clear()

    # --- its API ---

    def _answer(self, method, path, heads, body):
        assert heads["authorization"] == f"Bot {TOKEN}"
        if "multipart" in heads.get("content-type", ""):
            mark = heads["content-type"].split("boundary=")[1].encode()
            fields = [part.partition(b"\r\n\r\n") for part in body.split(b"--" + mark)[1:-1]]
            self.files.append((fields[1][0].decode(), fields[1][2][:-2].decode()))
            body = fields[0][2][:-2]
        said = json.loads(body) if body else None
        self.asked.append((method, path, said))
        if self.answers:
            return self.answers.pop(0)
        where = path.partition("?")[0].strip("/").split("/")
        if where[0] == "interactions" or "thread-members" in where:
            return 204, None
        if where[0] == "users":
            return 200, {"id": where[1], "username": "the-owner"}
        if where[-1] == "threads":  # on a message of the channel's, whose id it takes
            if where[3] in self.threads:
                return 400, {"message": "A thread has already been created for this message", "code": 160004}
            assert self.messages[where[3]]["channel_id"] == CHANNEL and 0 < len(said["name"]) <= 100
            self.threads[where[3]] = said["name"]
            return 201, {"id": where[3]}
        if where[1] != CHANNEL and where[1] not in self.threads:
            return 404, {"message": "Unknown Channel", "code": 10003}
        if len(where) == 2:
            if method == "DELETE":
                self.delete(where[1])
            else:
                self.threads[where[1]] = said["name"]
            return 200, {}
        if method == "GET":
            after, most = int(path.split("after=")[1].split("&")[0]), int(path.split("limit=")[1])
            found = [m for m in self.messages.values() if m["channel_id"] == where[1] and int(m["id"]) > after][:most][::-1]
            for message in found if self.says_it_again else ():
                self.tell("MESSAGE_CREATE", message)
            return 200, found
        if method == "POST":
            assert len(said["content"]) <= 2000 and said["content"]
            kept = next((m for m in self.messages.values() if m.get("nonce") == said.get("nonce") is not None), None)
            if kept is None:
                kept = {"id": self.id(), "channel_id": where[1], "author": {"id": BOT}, **said}
                self.messages[kept["id"]] = kept
                if self.at_once and self.at_once[0] in kept["content"]:
                    self.write(self.at_once[1])
                    time.sleep(0.05)
            return 200, kept
        if where[3] not in self.messages:
            return 404, {"message": "Unknown Message", "code": 10008}
        if method == "DELETE":
            self.gone.append(self.messages.pop(where[3]))
            return 204, None
        assert len(said["content"]) <= 2000
        self.messages[where[3]].update(said)
        return 200, self.messages[where[3]]

    # --- the owner, on the phone ---

    @property
    def thread(self):
        return list(self.threads)[-1]

    def write(self, text, *, author=OWNER, thread=None, heard=True, **more):
        message = {"id": self.id(), "channel_id": thread or self.thread, "author": {"id": author}, "content": text, **more}
        self.messages[message["id"]] = message
        if heard:
            self.tell("MESSAGE_CREATE", message)

    def delete(self, thread=None):
        """The thread goes, with all that is in it; the message it hung on stays."""
        self.threads.pop(thread := thread or self.thread)
        self.messages = {n: m for n, m in self.messages.items() if m["channel_id"] != thread}
        self.tell("THREAD_DELETE", {"id": thread, "parent_id": CHANNEL, "type": 11})

    async def press(self, message, label, *, author=OWNER, values=None):
        """A press on the button that says `label`, or a choice in the menu of that name, as fast as a person might."""
        await asyncio.sleep(0.05)
        part = next(p for row in message["components"] for p in row["components"]
                    if label in (p.get("label"), p.get("placeholder")))
        self.tell("INTERACTION_CREATE", {"id": self.id(), "token": "it", "channel_id": message["channel_id"],
                                         "member": {"user": {"id": author}},
                                         "data": {"custom_id": part["custom_id"], "values": values or []}})

    def said(self):
        """What abc wrote in the threads and still stands, in order."""
        return [m["content"] for m in self.messages.values() if m["author"]["id"] == BOT and m["channel_id"] != CHANNEL]

    async def until(self, wanted, seconds=4.0):
        """The first message of abc's that holds `wanted`, or the first true value of it when it is a function."""
        for _ in range(int(seconds / 0.01)):
            if callable(wanted):
                if found := wanted():
                    return found
            elif found := next((m for m in self.messages.values() if m["author"]["id"] == BOT and wanted in m["content"]), None):
                return found
            await asyncio.sleep(0.01)
        raise AssertionError(f"never came: {wanted}; said {self.said()}; asked {[a[:2] for a in self.asked]}")
