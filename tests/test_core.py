import unittest

import server


class CoreRulesTest(unittest.TestCase):
    def test_safe_player_name_strips_unsafe_characters(self):
        self.assertEqual(server.safe_player_name(" Viper../\x1b[31m "), "Viper31m")

    def test_mismatch_count_handles_substitutions_and_length_delta(self):
        self.assertEqual(server.mismatch_count("x7Vq", "x7Vq"), 0)
        self.assertEqual(server.mismatch_count("x7Vq", "x7Vw"), 1)
        self.assertEqual(server.mismatch_count("x7Vq", "x7"), 2)
        self.assertEqual(server.mismatch_count("x7", "x7Vq"), 2)

    def test_points_reward_streak_speed_and_longer_targets(self):
        fast_short = server.calculate_points(reaction_ms=300.0, streak=1, target_length=4)
        fast_streak = server.calculate_points(reaction_ms=300.0, streak=4, target_length=4)
        fast_long = server.calculate_points(reaction_ms=300.0, streak=4, target_length=7)
        slow_long = server.calculate_points(reaction_ms=1300.0, streak=4, target_length=7)

        self.assertGreater(fast_streak.points, fast_short.points)
        self.assertGreater(fast_long.points, fast_streak.points)
        self.assertGreater(fast_long.points, slow_long.points)
        self.assertEqual(fast_streak.multiplier, 1.75)


if __name__ == "__main__":
    unittest.main()

