import time


class Watchdog:
    def __init__(self, missed_limit):
        self.missed_limit = missed_limit
        self.last_ok = time.time()
        self.missed = 0

    def beat(self):
        self.last_ok = time.time()
        self.missed = 0

    def miss(self):
        self.missed += 1
        return self.missed >= self.missed_limit
