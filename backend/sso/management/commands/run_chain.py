"""Runs the private blockchain (three nodes) until Ctrl+C:  manage.py run_chain"""
import time

from django.core.management.base import BaseCommand, CommandError

from core.tools import ToolError
from sso.chain import NODES, ChainDown, ChainRefused, Network


class Command(BaseCommand):
    help = "Starts the three blockchain nodes and keeps them running."

    def handle(self, *args, **options):
        network = Network()
        try:
            network.start()
        except (ChainDown, ChainRefused, ToolError) as problem:
            raise CommandError(str(problem)) from None
        try:
            for node, name in zip(network.nodes, NODES):
                info = node.call("getinfo")
                self.stdout.write(f"{name}: running, {info['blocks']} blocks, {info['connections']} connections")
            self.stdout.write("The blockchain is ready. Press Ctrl+C to stop it.")
            self.stdout.flush()
            while all(service.process.poll() is None for service in network.running.values()):
                time.sleep(1)
            raise CommandError("A node stopped.")
        except KeyboardInterrupt:
            pass
        finally:
            network.stop()
