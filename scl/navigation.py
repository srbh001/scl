"""Search and navigation state shared by the sidebar and its pickers."""

STATUS = {"working": "working", "waiting": "needs you", "done": "finished",
          "limit": "usage limit", "idle": "idle", "offline": "offline", "closed": "closed"}
COLOUR = {"working": "cyan", "waiting": "yellow", "done": "green",
          "limit": "red", "offline": "red", "closed": "soft", "idle": "soft"}


def search(items, query):
    """Match every word across title and context; prefer title matches.

    Stable ties preserve the caller's recent-first or action order.
    """
    words = query.casefold().split()
    if not words:
        return list(items)
    matches = []
    for i, item in enumerate(items):
        label = item["label"].casefold()
        text = " ".join(str(item.get(k, "")) for k in
                        ("label", "detail", "keywords")).casefold()
        if all(word in text for word in words):
            rank = sum(0 if label.startswith(word) else 1 if word in label else 2
                       for word in words)
            matches.append((rank, i, item))
    return [item for _, _, item in sorted(matches)]


class History:
    """Back/forward across chats, without reviving closed or hidden sessions."""
    def __init__(self):
        self.ids, self.index = [], -1

    def visit(self, id_):
        if self.index >= 0 and self.ids[self.index] == id_:
            return
        self.ids = (self.ids[:self.index + 1] + [id_])[-100:]
        self.index = len(self.ids) - 1

    def step(self, direction, available):
        i = self.index + direction
        while 0 <= i < len(self.ids):
            if self.ids[i] in available and self.ids[i] != self.ids[self.index]:
                self.index = i
                return self.ids[i]
            i += direction
        return None

    def recent(self):
        return list(dict.fromkeys(reversed(self.ids)))
