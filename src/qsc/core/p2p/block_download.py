# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.


class BlockDownloadWindow:
    """Pipelined block download: request a window, apply contiguously.

    ``max_buffered_bytes`` bounds the bytes of received blocks waiting for
    their turn to be applied. When the buffer reaches the limit, the window
    stops asking for new blocks until writing them frees space, so a wide
    window does not grow memory without bound.
    """

    def __init__(self, start_block: int, end_block: int, window: int,
                 max_buffered_bytes: int = 0):
        self.next_apply = int(start_block)
        self.next_request = int(start_block)
        self.end_block = int(end_block)
        self.window = max(1, int(window))
        self.max_buffered_bytes = max(0, int(max_buffered_bytes or 0))
        self.buffered_bytes = 0
        self.requested = set()
        self.buffer = {}

    @staticmethod
    def _block_bytes(block) -> int:
        size = getattr(block, 'size', 0)
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            return 0
        return size

    def _buffer_full(self) -> bool:
        return (self.max_buffered_bytes > 0
                and self.buffered_bytes >= self.max_buffered_bytes)

    def requests(self) -> list:
        numbers = []
        while (self.next_request <= self.end_block
               and len(self.requested) < self.window
               and not self._buffer_full()):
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
        self.buffered_bytes += self._block_bytes(block)
        return True

    def ready(self) -> list:
        blocks = []
        while self.next_apply in self.buffer:
            block = self.buffer.pop(self.next_apply)
            if block is not None:
                self.buffered_bytes -= self._block_bytes(block)
                if self.buffered_bytes < 0:
                    self.buffered_bytes = 0
                blocks.append(block)
            self.next_apply += 1
        return blocks

    @property
    def finished(self) -> bool:
        return self.next_apply > self.end_block

    @property
    def outstanding(self) -> set:
        return set(self.requested)
