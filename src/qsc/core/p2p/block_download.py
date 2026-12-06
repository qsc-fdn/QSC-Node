# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.


class BlockDownloadWindow:
    """Pipelined block download: request a window, apply contiguously."""

    def __init__(self, start_block: int, end_block: int, window: int):
        self.next_apply = int(start_block)
        self.next_request = int(start_block)
        self.end_block = int(end_block)
        self.window = max(1, int(window))
        self.requested = set()
        self.buffer = {}

    def requests(self) -> list:
        numbers = []
        while self.next_request <= self.end_block and len(self.requested) < self.window:
            number = self.next_request
            self.next_request += 1
            self.requested.add(number)
            numbers.append(number)
        return numbers

    def skip(self, number: int):
        self.requested.discard(number)
        if number >= self.next_apply:
            self.buffer.setdefault(number, None)

    def receive(self, number: int, block) -> bool:
        if number < self.next_apply or number > self.end_block:
            return False
        if number in self.buffer:
            return False
        self.requested.discard(number)
        self.buffer[number] = block
        return True

    def ready(self) -> list:
        blocks = []
        while self.next_apply in self.buffer:
            block = self.buffer.pop(self.next_apply)
            if block is not None:
                blocks.append(block)
            self.next_apply += 1
        return blocks

    @property
    def finished(self) -> bool:
        return self.next_apply > self.end_block

    @property
    def outstanding(self) -> set:
        return set(self.requested)
