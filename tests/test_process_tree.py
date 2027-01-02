import unittest

from signallantern.process_tree import arrange_tree, matches
from signallantern.sensors import ProcessInfo


def process(pid, parent, cpu=0.0, name="p"):
    return ProcessInfo(pid, f"{name}{pid}", "danne", cpu, 100, 1, parent)


def order(item):
    return -item.cpu, item.pid


class ProcessTreeTests(unittest.TestCase):
    def test_order_and_line_art(self):
        rows = arrange_tree([process(1, 0), process(2, 1, 1), process(3, 1, 9), process(4, 3), process(5, 99)], order, set())
        self.assertEqual([(item.pid, art) for item, art in rows], [(1, ""), (3, "├─"), (4, "│ └─"), (2, "└─"), (5, "")])

    def test_folded_branch(self):
        rows = arrange_tree([process(1, 0), process(2, 1), process(3, 2)], order, {2, 3})
        self.assertEqual([(item.pid, art) for item, art in rows], [(1, ""), (2, "└─[+]")])

    def test_deep_and_odd_trees(self):
        chain = [process(pid, pid - 1) for pid in range(1, 3000)]
        self.assertEqual(len(arrange_tree(chain, order, set())), 2999)
        arrange_tree([process(1, 1), process(2, 3), process(3, 2)], order, set())

    def test_search(self):
        item = process(42, 1, name="Fire")
        self.assertTrue(matches(item, "fire") and matches(item, "DANNE") and matches(item, "42"))
        self.assertFalse(matches(item, "chrome"))


if __name__ == "__main__":
    unittest.main()
