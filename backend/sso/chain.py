"""The private blockchain behind "sign in with a blockchain key": three MultiChain nodes and what is written on them.

After Tanriverdi (2020), doi 10.35377/saucis.03.03.757459. Node 0 belongs to the sign-in service and is the only one
that may write. Node 1 belongs to Doc2All and node 2 to the second website: they only read. Every node holds a full
copy and can read all of it, so nothing personal is ever written: no password, no email, no name, no private key.

    stream "users"     key = the public address                  {"status": "active" or "removed"}
    stream "sessions"  key = hash of a ticket, and a visit's id  {"type": "grant", "address", "site", "sid", "at"}
                       key = a visit's id                        {"type": "end"}
"""
import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

from core import tools

NAME = "doc2all"
SIGN_IN, DOC2ALL, SHOP = 0, 1, 2
NODES = ("sign-in service", "Doc2All", "second website")


class ChainDown(Exception):
    """The node does not answer."""


class ChainRefused(Exception):
    """The node answered no: a missing permission, for example."""


class Node:
    """Talks to one node, on this computer only. Its password is the one MultiChain made in that node's own folder."""

    def __init__(self, number, folder=None, port=None):
        self.folder = Path(folder or settings.CHAIN_DIR) / f"node{number}"
        self.port = (port or settings.CHAIN_PORT) + 10 * number
        self.rpc_port = self.port + 1

    def call(self, method, *params, timeout=5):
        try:
            lines = (self.folder / NAME / "multichain.conf").read_text(encoding="utf-8").splitlines()
            conf = dict(line.strip().split("=", 1) for line in lines if "=" in line)
            login = base64.b64encode(f"{conf['rpcuser']}:{conf['rpcpassword']}".encode()).decode()
            body = json.dumps({"method": method, "params": params, "id": 1}).encode()
            request = urllib.request.Request(f"http://127.0.0.1:{self.rpc_port}", body, {"Authorization": f"Basic {login}"})
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    answer = json.load(response)
            except urllib.error.HTTPError as problem:
                answer = json.loads(problem.read())
        except (OSError, ValueError, KeyError):
            raise ChainDown("The blockchain is not running.") from None
        if answer.get("error"):
            if answer["error"].get("code") == -28:  # still starting
                raise ChainDown("The blockchain is starting.")
            raise ChainRefused(answer["error"].get("message", "refused"))
        return answer["result"]

    def write(self, stream, key, data):
        """Writes from the one address that readers trust. Plain "publish" may pick any address allowed to write."""
        return self.call("publishfrom", sign_in_address(self.folder.parent), stream, key, {"json": data})

    def items(self, stream, key):
        """What the sign-in service wrote under this key, oldest first. Anything written by another address is ignored."""
        writer = sign_in_address(self.folder.parent)
        found = self.call("liststreamkeyitems", stream, key, False, 1000)
        return [item["data"]["json"] for item in found
                if item["publishers"] == [writer] and item.get("valid", True) and isinstance(item["data"], dict) and "json" in item["data"]]


def sign_in_address(folder=None):
    """The address of the sign-in service, noted once when the chain was made. Readers trust this writer only."""
    try:
        return (Path(folder or settings.CHAIN_DIR) / "sign-in-address.txt").read_text(encoding="ascii").strip()
    except OSError:
        raise ChainDown("The blockchain was never started.") from None


class Network:
    """Makes the chain the first time, then starts and stops its three nodes."""

    def __init__(self, folder=None, port=None):
        self.folder = Path(folder or settings.CHAIN_DIR)
        self.nodes = [Node(n, self.folder, port) for n in range(3)]
        self.running = {}

    def _launch(self, number):
        node = self.nodes[number]
        node.folder.mkdir(parents=True, exist_ok=True)
        chain = NAME if number == SIGN_IN else f"{NAME}@127.0.0.1:{self.nodes[SIGN_IN].port}"
        arguments = [chain, f"-datadir={node.folder}", f"-port={node.port}", f"-rpcport={node.rpc_port}", "-bind=127.0.0.1",
                     "-rpcbind=127.0.0.1", "-rpcallowip=127.0.0.1"]  # nothing outside this computer reaches a node
        self.running[number] = tools.start_service("multichaind", arguments, node.folder, node.folder / "node.log")

    def open(self, number, within=60):
        """Starts one node and waits until it answers."""
        self._launch(number)
        end = time.monotonic() + within
        while time.monotonic() < end:
            try:
                return self.nodes[number].call("getinfo")
            except ChainDown:
                if self.running[number].process.poll() is not None:
                    raise ChainDown(f"The node of the {NODES[number]} stopped. See {self.nodes[number].folder / 'node.log'}") from None
                time.sleep(0.1)
        raise ChainDown(f"The node of the {NODES[number]} did not start in time.")

    def _join(self, number):
        """First start of a reading node: it prints its address and stops; node 0 lets that address connect, no more."""
        folder = self.nodes[number].folder
        if (folder / "joined").exists():
            return
        self._launch(number)
        service = self.running.pop(number)
        service.process.wait(timeout=60)
        service.end()
        words = (folder / "node.log").read_text(encoding="utf-8", errors="replace")
        if " grant " not in words:
            raise ChainDown(f"The node of the {NODES[number]} could not join. See {folder / 'node.log'}")
        self._patiently(SIGN_IN, "grant", words.split(" grant ", 1)[1].split()[0], "connect")
        (folder / "joined").touch()

    def _patiently(self, number, method, *params):
        """Asks again while a new chain settles: its first block, or a stream, has not arrived on this node yet."""
        end = time.monotonic() + 30
        while True:
            try:
                return self.nodes[number].call(method, *params)
            except ChainRefused:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def start(self):
        try:
            writer = self.nodes[SIGN_IN]
            if not (writer.folder / NAME / "params.dat").is_file():
                writer.folder.mkdir(parents=True, exist_ok=True)
                tools.multichain_create(NAME, writer.folder)
            self.open(SIGN_IN)
            if not (self.folder / "sign-in-address.txt").is_file():
                made = [stream["name"] for stream in writer.call("liststreams")]
                for stream in ("users", "sessions"):
                    if stream not in made:
                        self._patiently(SIGN_IN, "create", "stream", stream, False)  # false: only its maker may write
                (self.folder / "sign-in-address.txt").write_text(writer.call("getaddresses")[0], encoding="ascii")
            for number in (DOC2ALL, SHOP):
                self._join(number)
                self.open(number)
            self._patiently(SIGN_IN, "subscribe", ["users", "sessions"])
            self._patiently(DOC2ALL, "subscribe", ["sessions"])
            self._patiently(SHOP, "subscribe", ["sessions"])
        except BaseException:
            self.stop()
            raise
        return self

    def stop(self, number=None):
        for n in [number] if number is not None else sorted(self.running, reverse=True):
            service = self.running.pop(n, None)
            if service is None:
                continue
            try:
                self.nodes[n].call("stop")
                service.process.wait(timeout=20)
            except Exception:  # it did not answer: ended below, with everything it started
                pass
            service.end()
