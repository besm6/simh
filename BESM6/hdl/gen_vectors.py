#!/usr/bin/env python3
"""
Test vectors for au_divide.v from the reference model tools/b6div.py.
Prints lines "x y q" (hex, 42-bit AU mantissas): random dividends (normalized
and not, both signs), random normalized divisors, edge values, exact integer
divisions and the steps of the Диспак literal chains.

    python3 gen_vectors.py [N] > vectors.hex
"""

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                '..', 'tools'))
import b6div  # noqa: E402

M42 = (1 << 42) - 1
TOP = b6div.BIT41           # 1.0 in mantissa units


def row(x, y):
    q = b6div.au_mantissa_div(x, y)
    return f'{x & M42:011x} {y & M42:011x} {q & M42:011x}'


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100000
    rnd = random.Random(4)
    rows = []
    # Edge values of the dividend and divisor
    xs = [0, 1, -1, TOP - 1, -TOP, TOP >> 1, -(TOP >> 1), -(TOP >> 1) - 1]
    ys = [TOP >> 1, TOP - 1, -TOP, -(TOP >> 1) - 1, (TOP >> 1) + 1]
    rows += [row(x, y) for x in xs for y in ys]
    # Steps of the БЕМШ literal chains (successive divisions by 10)
    for _, m, k, _ in b6div.LITERALS:
        w = b6div.int_word(m)
        for _ in range(k):
            x, _ = b6div.split(w)
            y, _ = b6div.split(b6div.TEN)
            rows.append(row(x, y))
            w = b6div.divide(w, b6div.TEN)
    # Exact integer divisions
    for _ in range(2000):
        yi = rnd.randrange(1, 1 << 20) * rnd.choice((1, -1))
        k = rnd.randrange(1, 1 << 19) * rnd.choice((1, -1))
        x, _ = b6div.split(b6div.int_word(yi * k))
        y, _ = b6div.split(b6div.int_word(yi))
        rows.append(row(x, y))
    # Random mantissas
    while len(rows) < n:
        x = rnd.randrange(-TOP, TOP)
        y = rnd.randrange(TOP >> 1, TOP) * rnd.choice((1, -1))
        rows.append(row(x, y))
    print('\n'.join(rows))


if __name__ == '__main__':
    main()
