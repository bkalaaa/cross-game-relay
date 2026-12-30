import math, unittest
import numpy as np
from relay import Player, mask, U, V, HALF


class Geometry(unittest.TestCase):
    def test_blocked(self):
        p = Player(2, 0.1, vz=-4)
        p.move(0.1)
        self.assertEqual(p.side, 0)
        self.assertGreater(p.z, 0)

    def test_sweep(self):
        p = Player(1.7, 0.1, vx=-1, vz=-1)
        p.move(0.5)
        self.assertEqual(p.side, 0)

    def test_velocity(self):
        p = Player(0.5, 0.05, 0.23, vx=0.3, vz=-2)
        remote = p.view(1)
        p.move(0.05)
        self.assertEqual(p.side, 1)
        self.assertAlmostEqual(p.x, remote["x"] - 0.015)
        self.assertAlmostEqual(p.z, remote["z"] + 0.1)
        self.assertAlmostEqual(math.sin(p.yaw), math.sin(remote["yaw"]))
        self.assertEqual((p.vx, p.vz), (-0.3, 2))

    def test_back(self):
        self.assertFalse(mask(Player(yaw=math.pi))[0].any())

    def test_off_axis(self):
        for x, z, yaw in [(0.6, 3, 0.14), (-1, 2, -0.64), (0, 4, 0), (0.2, 0.05, 1.25)]:
            p = Player(x, z, yaw)
            a, _ = mask(p)
            # Independent ray test in the destination frame.
            q = p.view(1)
            forward = -np.cos(q["yaw"]) + U * np.sin(q["yaw"])
            d = -q["z"] / np.where(forward == 0, 1, forward)
            world_x = q["x"] + d * (np.sin(q["yaw"]) + U * np.cos(q["yaw"]))
            world_y = 1.6 + V[:, None] * d
            expected = (
                (d > 0) & (abs(world_x) < HALF) & (world_y >= 0) & (world_y < 3.5)
            )
            np.testing.assert_array_equal(a, expected)


if __name__ == "__main__":
    unittest.main()
