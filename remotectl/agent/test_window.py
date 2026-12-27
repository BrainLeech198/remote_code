"""Render the exact image displayed in the dedicated Tk test window."""

import base64

WIDTH, HEIGHT = 320, 180
_SEGMENTS = ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "acdefg", "abc", "abcdefg", "abcdfg")
_BARS = ((4, 0, 20, 4), (20, 4, 24, 20), (20, 24, 24, 40),
         (4, 40, 20, 44), (0, 24, 4, 40), (0, 4, 4, 20), (4, 20, 20, 24))


def render(image, count):
    image.put("#f1f5f9", to=(0, 0, WIDTH, HEIGHT))
    image.put("#2563eb" if count == 0 else "#15803d", to=(65, 55, 255, 120))
    digits = str(count % 10000)
    x = (WIDTH - (28 * len(digits) - 4)) // 2
    for digit in digits:
        for name in _SEGMENTS[int(digit)]:
            a, b, c, d = _BARS[ord(name) - ord("a")]
            image.put("#ffffff", to=(x + a, 65 + b, x + c, 65 + d))
        x += 28


def screenshot(image):
    return base64.b64encode(image.tk.call(str(image), "data", "-format", "png")).decode("ascii")
