#!/usr/bin/env python3
"""
ВЫДИНС вне ОС: описание конфигурации -> вариант ГЕНС-а в образе тома 2053.

Скрипт исполняет подлинный код ВЫДИНС из самого образа (логические зоны
0752/0753, физические 0756/0757) на маленьком интерпретаторе БЭСМ-6 в режиме
пользователя - так же, как его запускает задание examples/gens.b6:

    текст описания  -> ячейки 0100... (ГОСТ 10859, по 6 байт в слове)
    номер варианта  -> ячейка 077
    пуск с 02000    (Э70 ЗОН753, подготовка текста, Э70 ЗОН752/753, БЕЗВАР)

Экстракоды:
    Э70  обмен с системным диском (устройство 030), физ. зона = лог. + 4;
         запись идёт в образ, СС[3]/СС[7] пересчитываются (сумма данных
         с циклическим переносом, как ждёт ВЫЗСВС)
    Э64  печать - на стандартный вывод
    Э74  конец задачи

Образ меняется на месте и только если ВЫДИНС дошёл до записи (сообщение
«ЗАПИСАН ВАРИАНТ NN»). При ошибках в описании ВЫДИНС печатает их и
заканчивается без записи.

Формат описания (инструкция ВЫДИНС, besm6.github.io wiki/Dispak-tests.md):
каждый раздел - НАЗВАНИЕ, пробел(ы), параметры, в конце надчёркивание ‾;
название с первой позиции строки, значимы 5 букв; конец всего - _.
Пример:

    МЛЗАГ 2053-560‾
    НОММА 3‾
    ГОД 2020‾
    ТЕРМ VТ:1-30‾
    _

Переводы строк в машину не идут (раздел кончается ‾), хвостовые пробелы
строк и пустые строки отбрасываются; если _ нет, он дописывается.
Латинские буквы, совпадающие по начертанию с русскими (A B C E H K M O P T
X Y), считаются русскими, как на перфокарте; строчные - прописными.
~ можно писать вместо ‾.

    python3 tools/vydins.py <описание> <образ> [-n ВАРИАНТ] [--dry-run]

-n - номер варианта (ячейка 077, по умолчанию 1): ВЫДИНС заменяет N-й
вариант той же машины (НОММА), а если такого нет - занимает первый свободный
слот под номером «число вариантов машины + 1».
"""
import argparse
import struct
import sys

WORD = 8                            # байт на слово в образе диска
ZONE_WORDS = 8 + 1024               # 8 служебных + 1024 данных
ZONE_OFFSET = 4                     # физическая зона = логическая + 4
SYSDISK = 0o30                      # номер устройства системного диска в Э70
CODE_ZONES = (0o752, 0o753)         # ВЫДИНС: страницы 1 и 2 (02000, 04000)
START = 0o2000
TEXT_ADDR = 0o100
TEXT_END = 0o2000                   # ПОДГОТ переносит 0100-01777
VARIANT_CELL = 0o77
MAX_STEPS = 50_000_000

M48 = (1 << 48) - 1
ADDR = 0o77777
BIT40 = 1 << 39
BIT41 = 1 << 40
BIT42 = 1 << 41
BIT48 = 1 << 47
BITS40 = (1 << 40) - 1
BITS41 = (1 << 41) - 1
BITS42 = (1 << 42) - 1
U64 = (1 << 64) - 1

RAU_NORM_DISABLE, RAU_ROUND_DISABLE = 0o01, 0o02
RAU_LOG, RAU_MULT, RAU_ADD, RAU_OVF_DISABLE = 0o04, 0o10, 0o20, 0o40
RAU_MODE = RAU_LOG | RAU_MULT | RAU_ADD

# ГОСТ 10859 -> Unicode (svs_punchcard.c, gost_to_unicode).
GOST = (
    "0123456789+-/,.\u2423"
    "\u23e8\u2191()\u00d7=;[]*\u2018\u2019\u2260<>:"
    "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЫЬЭЮЯD"
    "FGIJLNQRSUVWZ\u203e\u2a7d\u2a7e"
    "\u2228\u2227\u2283\u00ac\u00f7\u2261%\u25c7"
    "|\u2015_!\"Ъ\u00b0\u2032"
)
assert len(GOST) == 0o140
GOST_SPACE, GOST_OVERLINE, GOST_UNDERLINE = 0o17, 0o115, 0o132
TO_GOST = {ch: i for i, ch in enumerate(GOST)}
TO_GOST.update({" ": GOST_SPACE, "~": GOST_OVERLINE, "Ё": TO_GOST["Е"]})
for lat, cyr in zip("ABCEHKMOPTXY", "АВСЕНКМОРТХУ"):
    TO_GOST[lat] = TO_GOST[cyr]


class Halt(Exception):
    """Конец задачи (Э74) или аварийный останов."""

    def __init__(self, msg=None):
        super().__init__(msg)
        self.msg = msg


def cyclic_sum48(words):
    """Сумма с циклическим переносом по 48 разрядам (СЛЦ, ПОДКС)."""
    s = 0
    for w in words:
        s += w & M48
        s = (s & M48) + (s >> 48)
    return s


def highest_bit(val):
    """48-й разряд -> 1, 47-й -> 2 ...; единица 1-го разряда и 0 -> 48."""
    return 48 - max(val.bit_length() - 1, 0)


def trunc_div2(x):
    """Деление на 2 с отсечением к нулю, как в C."""
    return x // 2 if x >= 0 else -((-x) // 2)


class Image:
    """Образ диска: слова по 8 байт, 48 разрядов значения + тег."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            self.data = bytearray(f.read())
        if len(self.data) % (ZONE_WORDS * WORD):
            sys.exit("vydins: %s не кратен размеру зоны (%d слов)"
                     % (path, ZONE_WORDS))
        self.nzones = len(self.data) // (ZONE_WORDS * WORD)
        self.dirty = set()

    def _raw(self, z, i):
        off = (z * ZONE_WORDS + i) * WORD
        return struct.unpack_from("<Q", self.data, off)[0]

    def _put(self, z, i, raw):
        struct.pack_into("<Q", self.data, (z * ZONE_WORDS + i) * WORD, raw)

    def check(self, z):
        if not 0 <= z < self.nzones:
            raise Halt("Э70: зоны %04o нет в образе (%d зон)" % (z, self.nzones))

    def read(self, z):
        self.check(z)
        return [self._raw(z, 8 + i) & M48 for i in range(1024)]

    def write(self, z, words):
        self.check(z)
        for i, v in enumerate(words):
            raw = self._raw(z, 8 + i)
            self._put(z, 8 + i, (raw & ~M48 & U64) | (v & M48))
        cs = cyclic_sum48(words)
        for k in (3, 7):
            self._put(z, k, (self._raw(z, k) & ~M48 & U64) | cs)
        self.dirty.add(z)

    def save(self):
        with open(self.path, "r+b") as f:
            f.write(self.data)


def deck_to_gost(text):
    """Текст описания -> байты ГОСТ, как их видит ВЫДИНС в 0100..."""
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.rstrip()
        if not line:
            continue
        for col, ch in enumerate(line, 1):
            code = TO_GOST.get(ch.upper(), TO_GOST.get(ch))
            if code is None:
                sys.exit("vydins: строка %d, позиция %d: символа %r нет в ГОСТ 10859"
                         % (lineno, col, ch))
            out.append(code)
            if code == GOST_UNDERLINE:
                return out
    out.append(GOST_UNDERLINE)
    return out


def pack_bytes(codes):
    """По 6 байт в слово, первый байт - старший."""
    words = []
    for i in range(0, len(codes), 6):
        chunk = codes[i:i + 6] + [0] * (6 - len(codes[i:i + 6]))
        w = 0
        for c in chunk:
            w = (w << 8) | c
        words.append(w)
    return words


class Printer:
    """Э64: построчная печать на стандартный вывод."""

    WIDTH = 128

    def __init__(self, out):
        self.out = out
        self.line = []
        self.pos = 0

    def newline(self):
        self.out.write("".join(self.line).rstrip() + "\n")
        self.line = []
        self.pos = 0

    def goto(self, p):
        if p < self.pos:
            self.newline()
        self.pos = p

    def put(self, ch):
        if self.pos >= self.WIDTH:
            self.newline()
        if len(self.line) <= self.pos:
            self.line.extend(" " * (self.pos + 1 - len(self.line)))
        self.line[self.pos] = ch
        self.pos += 1

    def finish(self, skip):
        if self.line or self.pos:
            self.newline()
        self.out.write("\n" * skip)
        self.out.flush()


class Machine:
    def __init__(self, image, out=sys.stdout):
        self.img = image
        self.mem = [0] * 0o100000
        self.M = [0] * 16
        self.MOD = 0
        self.mod_rk = False
        self.ACC = self.RMR = 0
        self.RAU = 0
        self.PC = START
        self.right = False
        self.out = out
        self.steps = 0

    # --- АУ (svs_arith.c) -------------------------------------------------

    @staticmethod
    def toalu(val):
        m = val & BITS41
        if m & BIT41:
            m |= BIT42
        return [m, (val >> 41) & 0o177]

    @staticmethod
    def negate(a):
        if a[0] & BIT41:
            a[0] |= BIT42
        a[0] = (~a[0] + 1) & BITS42
        if ((a[0] >> 1) ^ a[0]) & BIT41:
            a[0] >>= 1
            a[1] += 1
        if a[0] & BIT41:
            a[0] |= BIT42

    def normalize_and_round(self, acc, mr, rnd_rq):
        m, e = acc
        rr = 0
        if not self.RAU & RAU_NORM_DISABLE:
            i = (m >> 39) & 3
            if i == 0:
                r = m & BITS40
                if r:
                    cnt = highest_bit(r) - 9
                    rr = mr >> (40 - cnt)
                    m = (r << cnt) | rr
                    mr <<= cnt
                    e -= cnt
                else:
                    r = mr & BITS40
                    if not r:
                        self.ACC = 0
                        self.RMR &= ~BITS40 & M48
                        return
                    cnt = highest_bit(r) - 9
                    rr = mr
                    m = r << cnt
                    mr = 0
                    e -= 40 + cnt
                if rr:
                    rnd_rq = 0
            elif i == 3:
                r = ~m & BITS40
                if r:
                    cnt = highest_bit(r) - 9
                    r = (r << cnt) | ((1 << cnt) - 1)
                    rr = mr >> (40 - cnt)
                    m = BIT41 | (~r & BITS40) | rr
                    mr <<= cnt
                    e -= cnt
                else:
                    r = ~mr & BITS40
                    if r:
                        cnt = highest_bit(r) - 9
                        rr = mr
                        r = (r << cnt) | ((1 << cnt) - 1)
                        m = BIT41 | (~r & BITS40)
                        mr = 0
                        e -= 40 + cnt
                    else:
                        rr = 1
                        m = BIT41
                        mr = 0
                        e -= 80
                if rr:
                    rnd_rq = 0
        if e & 0x8000 or e < 0:
            self.ACC = 0
            self.RMR &= ~BITS40 & M48
            return
        if not self.RAU & RAU_ROUND_DISABLE and rnd_rq:
            m |= 1
        if not m & U64 and not self.RAU & RAU_NORM_DISABLE:
            self.ACC = 0
            self.RMR &= ~BITS40 & M48
            return
        self.ACC = ((e & 0o177) << 41) | (m & BITS41)
        self.RMR = (self.RMR & ~BITS40 & M48) | (mr & BITS40)
        if e & 0x80 and not self.RAU & RAU_OVF_DISABLE:
            raise Halt("переполнение АУ")

    def add(self, val, neg_acc, neg_val):
        acc, word = self.toalu(self.ACC), self.toalu(val)
        if not neg_acc:
            if neg_val:
                self.negate(word)
        elif not neg_val:
            self.negate(acc)
        else:
            if acc[0] & BIT41:
                self.negate(acc)
            if not word[0] & BIT41:
                self.negate(word)
        diff = acc[1] - word[1]
        if diff < 0:
            diff, a1, a2 = -diff, acc, word
        else:
            a1, a2 = word, acc
        mr = rnd_rq = 0
        neg = a1[0] & BIT41
        m1 = a1[0]
        if diff == 0:
            pass
        elif diff <= 40:
            mr = (m1 << (40 - diff)) & BITS40
            rnd_rq = mr != 0
            m1 = ((m1 >> diff) | ((-1 << (40 - diff)) if neg else 0)) & BITS42
        elif diff <= 80:
            diff -= 40
            rnd_rq = m1 != 0
            mr = ((m1 >> diff) | ((-1 << (40 - diff)) if neg else 0)) & BITS40
            m1 = BITS42 if neg else 0
        else:
            rnd_rq = m1 != 0
            if neg:
                mr, m1 = BITS40, BITS42
            else:
                mr = m1 = 0
        m = m1 + a2[0]
        e = a2[1]
        if (m >> 40) & 3 in (1, 2):
            rnd_rq |= m & 1
            mr = (mr >> 1) | ((m & 1) << 39)
            m >>= 1
            e += 1
        self.normalize_and_round([m, e], mr, rnd_rq)

    def multiply(self, val):
        if not self.ACC or not val:
            self.ACC = 0
            self.RMR &= ~BITS40 & M48
            return
        a, b = self.toalu(self.ACC), self.toalu(val)
        neg = 0
        if a[0] & BIT41:
            neg = 1
            self.negate(a)
        if b[0] & BIT41:
            neg ^= 1
            self.negate(b)
        e = a[1] + b[1] - 64
        alo, ahi = a[0] & 0xFFFFF, a[0] >> 20
        blo, bhi = b[0] & 0xFFFFF, b[0] >> 20
        l = alo * blo + ((alo * bhi + ahi * blo) << 20)
        mr = l & BITS40
        m = (l >> 40) + ahi * bhi
        if neg and (m or mr):
            mr = (~mr & BITS40) + 1
            m = ((~m & BITS40) + (mr >> 40)) | BIT41 | BIT42
            mr &= BITS40
        self.normalize_and_round([m, e], mr, mr != 0)

    def divide(self, val):
        if ((val ^ (val << 1)) & BIT41) == 0:
            raise Halt("деление на ноль")
        n, d = self.toalu(self.ACC), self.toalu(val)

        def int64(x):
            return x | (-1 << 40) if x & BIT41 else x
        nn, dd = int64(n[0]) * 2, int64(d[0]) * 2
        res, q = 0, BIT41
        if abs(nn) >= abs(dd):
            nn = trunc_div2(nn)
            n[1] += 1
        while q > 1:
            if nn == 0:
                break
            if abs(nn) < BIT40:
                nn *= 2
            elif (nn > 0) ^ (dd > 0):
                res -= q
                nn = 2 * nn + dd
            else:
                res += q
                nn = 2 * nn - dd
            q //= 2
        self.normalize_and_round([trunc_div2(res) & U64, n[1] - d[1] + 64], 0, 0)

    def change_sign(self, neg):
        acc = self.toalu(self.ACC)
        if neg:
            self.negate(acc)
        self.RMR = 0
        self.normalize_and_round(acc, 0, 0)

    def add_exponent(self, val):
        acc = self.toalu(self.ACC)
        acc[1] += val
        self.RMR = 0
        self.normalize_and_round(acc, 0, 0)

    def shift(self, i):
        self.RMR = 0
        if i > 0:
            if i < 48:
                self.RMR = (self.ACC << (48 - i)) & M48
                self.ACC >>= i
            else:
                self.RMR = self.ACC >> (i - 48)
                self.ACC = 0
        elif i < 0:
            i = -i
            if i < 48:
                self.RMR = self.ACC >> (48 - i)
                self.ACC = (self.ACC << i) & M48
            else:
                self.RMR = (self.ACC << (i - 48)) & M48
                self.ACC = 0

    @staticmethod
    def pack(val, mask):
        result = 0
        while mask:
            if mask & 1:
                result >>= 1
                if val & 1:
                    result |= BIT48
            mask >>= 1
            val >>= 1
        return result

    @staticmethod
    def unpack(val, mask):
        result = 0
        for _ in range(48):
            result <<= 1
            if mask & BIT48:
                if val & BIT48:
                    result |= 1
                val = (val << 1) & M48
            mask = (mask << 1) & M48
        return result

    def set_mode(self, mode):
        self.RAU = (self.RAU & ~RAU_MODE) | mode

    # --- экстракоды -------------------------------------------------------

    def e70(self, aex):
        info = self.mem[aex]
        zone = info & 0o7777
        dev = (info >> 12) & 0o77
        page = (info >> 30) & 0o37
        if dev != SYSDISK:
            raise Halt("Э70 %016o: устройство %02o, а есть только %02o"
                       % (info, dev, SYSDISK))
        base = page * 0o2000
        phys = zone + ZONE_OFFSET
        if info & BIT40:
            self.mem[base:base + 1024] = self.img.read(phys)
        else:
            self.img.write(phys, self.mem[base:base + 1024])

    def e64(self, aex):
        if aex in (0, 1):                   # листование - не нужно
            return
        mem = self.mem
        c = mem[aex]
        start = (self.M[(c >> 44) & 0o17] + ((c >> 24) & ADDR)) & ADDR
        end = (self.M[(c >> 20) & 0o17] + (c & ADDR)) & ADDR
        if end <= start:
            end = None                      # текст - до «конца текста»
        pr = Printer(self.out)
        state = {"addr": start, "byte": 0}

        def exhausted():
            return end is not None and state["addr"] > end

        def next_byte():
            w = mem[state["addr"]]
            ch = (w >> (40 - 8 * state["byte"])) & 0o377
            state["byte"] += 1
            if state["byte"] == 6:
                state["byte"] = 0
                state["addr"] = (state["addr"] + 1) & ADDR
            return ch

        def text():
            last = " "
            for _ in range(0o2000 * 6):
                if exhausted():
                    break
                ch = next_byte()
                if ch in (0o172, 0o231, 0o377):
                    break
                if ch in (0o175, 0o214):
                    pr.newline()
                elif ch in (0o174, 0o265):
                    for _ in range(next_byte()):
                        pr.put(last)
                elif ch in (0o173, 0o200):
                    pr.pos = next_byte() % Printer.WIDTH
                elif ch in (0o143, 0o341):
                    pass
                else:
                    last = GOST[ch] if ch < 0o140 and ch != GOST_SPACE else " "
                    pr.put(last)
            if state["byte"]:
                state["byte"] = 0
                state["addr"] = (state["addr"] + 1) & ADDR

        def word():
            w = mem[state["addr"]]
            state["addr"] = (state["addr"] + 1) & ADDR
            return w

        def digits(w, n, bits):
            n = max(1, n)
            for k in range(n - 1, -1, -1):
                pr.put("0123456789ABCDEF"[(w >> (bits * k)) & ((1 << bits) - 1)])

        ctl = aex + 1
        skip = 0
        for _ in range(0o10000):
            w = mem[ctl]
            fmt = (w >> 44) & 0o17
            pos = (w >> 36) & 0o177
            length = (w >> 24) & 0o177
            final = (w >> 23) & 1
            step = (w >> 12) & 0o177
            count = (w & 0o177) + 1
            pr.goto(pos)
            for k in range(count):
                if exhausted():
                    break
                elem = pr.pos
                if fmt in (0, 8):
                    text()
                elif fmt in (2, 10):
                    digits(word(), min(length, 16), 3)
                elif fmt in (6, 7, 14, 15):
                    digits(word(), min(length, 12), 4)
                else:                       # команды, числа - восьмерично
                    pr.put(" ")
                    digits(word(), 16, 3)
                if end is None:
                    break
                if k < count - 1:
                    pr.goto(elem + step)
            if final:
                skip = (w >> 20) & 7
            if end is None or exhausted():
                break
            ctl = aex + 1 if final else ctl + 1
        pr.finish(skip)

    def extracode(self, op, aex):
        self.M[14] = aex
        if op == 0o70:
            self.e70(aex)
        elif op == 0o64:
            self.e64(aex)
        elif op == 0o74:
            raise Halt()
        else:
            raise Halt("экстракод Э%o (Аисп %05o) не поддержан" % (op, aex))
        self.set_mode(RAU_LOG)

    # --- УУ (svs_cpu.c, cpu_one_instr) -----------------------------------

    def load(self, a):
        return self.mem[a & ADDR]

    def stack_fixup(self, addr, reg):
        if not addr and reg == 0o17:
            self.M[0o17] = (self.M[0o17] - 1) & ADDR

    def step(self):
        M, mem = self.M, self.mem
        pc = self.PC
        w = mem[pc]
        rk = w & 0xFFFFFF if self.right else (w >> 24) & 0xFFFFFF
        reg = rk >> 20
        if rk & (1 << 19):
            addr = rk & ADDR
            op = (rk >> 12) & 0o370
        else:
            addr = rk & 0o7777
            if rk & (1 << 18):
                addr |= 0o70000
            op = (rk >> 12) & 0o77
        nextpc = (pc + 1) & ADDR
        if self.right:
            self.PC = nextpc
            self.right = False
        else:
            self.right = True
        if self.mod_rk:
            addr = (addr + self.MOD) & ADDR
        next_mod = 0

        def jump(a):
            self.PC = a & ADDR
            self.right = False

        if op <= 0o37 and op not in (0o00, 0o01, 0o02, 0o03, 0o30, 0o31,
                                     0o32, 0o33, 0o34, 0o35, 0o36, 0o37):
            self.stack_fixup(addr, reg)
        aex = (addr + M[reg]) & ADDR

        if op == 0o00:                                      # зп
            mem[aex] = self.ACC
            if not addr and reg == 0o17:
                M[0o17] = (M[0o17] + 1) & ADDR
        elif op == 0o01:                                    # зпм
            mem[aex] = self.ACC
            M[0o17] = (M[0o17] - 1) & ADDR
            self.ACC = mem[M[0o17]]
            self.set_mode(RAU_LOG)
        elif op == 0o03:                                    # счм
            mem[M[0o17]] = self.ACC
            M[0o17] = (M[0o17] + 1) & ADDR
            self.ACC = self.load(aex)
            self.set_mode(RAU_LOG)
        elif 0o04 <= op <= 0o07:                            # сл вч вчоб вчаб
            self.add(self.load(aex), op in (0o06, 0o07), op in (0o05, 0o07))
            self.set_mode(RAU_ADD)
        elif op == 0o10:                                    # сч
            self.ACC = self.load(aex)
            self.set_mode(RAU_LOG)
        elif op == 0o11:                                    # и
            self.ACC &= self.load(aex)
            self.RMR = 0
            self.set_mode(RAU_LOG)
        elif op == 0o12:                                    # нтж
            self.RMR = self.ACC
            self.ACC ^= self.load(aex)
            self.set_mode(RAU_LOG)
        elif op == 0o13:                                    # слц
            self.ACC += self.load(aex)
            if self.ACC >> 48:
                self.ACC = (self.ACC + 1) & M48
            self.set_mode(RAU_MULT)
        elif op == 0o14:                                    # знак
            self.change_sign((self.load(aex) >> 40) & 1)
            self.set_mode(RAU_ADD)
        elif op == 0o15:                                    # или
            self.ACC |= self.load(aex)
            self.RMR = 0
            self.set_mode(RAU_LOG)
        elif op == 0o16:                                    # дел
            self.divide(self.load(aex))
            self.set_mode(RAU_MULT)
        elif op == 0o17:                                    # умн
            self.multiply(self.load(aex))
            self.set_mode(RAU_MULT)
        elif op == 0o20:                                    # сбр
            self.ACC = self.pack(self.ACC, self.load(aex))
            self.RMR = 0
            self.set_mode(RAU_LOG)
        elif op == 0o21:                                    # рзб
            self.ACC = self.unpack(self.ACC, self.load(aex))
            self.RMR = 0
            self.set_mode(RAU_LOG)
        elif op == 0o22:                                    # чед
            self.ACC = bin(self.ACC).count("1") + self.load(aex)
            if self.ACC >> 48:
                self.ACC = (self.ACC + 1) & M48
            self.set_mode(RAU_LOG)
        elif op == 0o23:                                    # нед
            if self.ACC:
                n = highest_bit(self.ACC)
                self.shift(48 - n)
                self.ACC = n + self.load(aex)
                if self.ACC >> 48:
                    self.ACC = (self.ACC + 1) & M48
            else:
                self.RMR = 0
                self.ACC = self.load(aex)
            self.set_mode(RAU_LOG)
        elif op == 0o24:                                    # слп
            self.add_exponent((self.load(aex) >> 41) - 64)
            self.set_mode(RAU_MULT)
        elif op == 0o25:                                    # вчп
            self.add_exponent(64 - (self.load(aex) >> 41))
            self.set_mode(RAU_MULT)
        elif op == 0o26:                                    # сд
            self.shift((self.load(aex) >> 41) - 64)
            self.set_mode(RAU_LOG)
        elif op == 0o27:                                    # рж
            self.RAU = (self.load(aex) >> 41) & 0o77
        elif op == 0o30:                                    # счрж
            self.ACC = (self.RAU & aex & 0o177) << 41
            self.set_mode(RAU_LOG)
        elif op == 0o31:                                    # счмр
            if (self.RAU & RAU_MODE) == RAU_LOG:
                self.ACC = self.RMR
            else:
                x = self.RMR
                self.ACC = (self.ACC & ~BITS41 & M48) | (self.RMR & BITS40)
                self.add_exponent((aex & 0o177) - 64)
                self.RMR = x
        elif op == 0o34:                                    # слпа
            self.add_exponent((aex & 0o177) - 64)
            self.set_mode(RAU_MULT)
        elif op == 0o35:                                    # вчпа
            self.add_exponent(64 - (aex & 0o177))
            self.set_mode(RAU_MULT)
        elif op == 0o36:                                    # сда
            self.shift((aex & 0o177) - 64)
            self.set_mode(RAU_LOG)
        elif op == 0o37:                                    # ржа
            self.RAU = aex & 0o77
        elif op == 0o40:                                    # уи
            M[aex & 0o17] = self.ACC & ADDR
            M[0] = 0
        elif op == 0o41:                                    # уим
            rg = aex & 0o17
            ad = self.ACC & ADDR
            if rg != 0o17:
                M[0o17] = (M[0o17] - 1) & ADDR
            self.ACC = mem[M[0o17] if rg != 0o17 else ad]
            M[rg] = ad
            M[0] = 0
            self.set_mode(RAU_LOG)
        elif op in (0o42, 0o43):                            # счи, счим
            if op == 0o43:
                mem[M[0o17]] = self.ACC
                M[0o17] = (M[0o17] + 1) & ADDR
            self.ACC = M[aex & 0o17]
            self.set_mode(RAU_LOG)
        elif op == 0o44:                                    # уии
            M[addr & 0o17] = M[reg]
            M[0] = 0
        elif op == 0o45:                                    # сли
            M[addr & 0o17] = (M[addr & 0o17] + M[reg]) & ADDR
            M[0] = 0
        elif 0o47 <= op <= 0o77 or op in (0o200, 0o210):    # экстракоды
            self.extracode(op if op <= 0o77 else op >> 3, aex)
        elif op == 0o220:                                   # мода
            next_mod = aex
        elif op == 0o230:                                   # мод
            self.stack_fixup(addr, reg)
            next_mod = self.load((addr + M[reg]) & ADDR) & ADDR
        elif op == 0o240:                                   # уиа
            M[reg] = addr
            M[0] = 0
        elif op == 0o250:                                   # слиа
            M[reg] = aex
            M[0] = 0
        elif op in (0o260, 0o270):                          # по, пе
            self.RMR = self.ACC
            if self.RAU & RAU_ADD:
                zero = not self.ACC & BIT41
            elif (self.RAU & (RAU_ADD | RAU_MULT)) == RAU_MULT:
                zero = not self.ACC & BIT48
            elif (self.RAU & RAU_MODE) == RAU_LOG:
                zero = not self.ACC
            else:
                zero = op == 0o270          # «пе» переходит, «по» - нет
            if zero == (op == 0o260):
                jump(aex)
        elif op == 0o300:                                   # пб
            jump(aex)
        elif op == 0o310:                                   # пв
            M[reg] = nextpc
            M[0] = 0
            jump(addr)
        elif op in (0o340, 0o360):                          # пио
            if not M[reg]:
                jump(addr)
        elif op == 0o350:                                   # пино
            if M[reg]:
                jump(addr)
        elif op == 0o370:                                   # цикл
            if M[reg]:
                M[reg] = (M[reg] + 1) & ADDR
                jump(addr)
        else:
            raise Halt("команда %08o (код %03o) недопустима в режиме задачи"
                       % (rk, op))

        if next_mod:
            self.MOD = next_mod
            self.mod_rk = True
        else:
            self.mod_rk = False

    def run(self):
        try:
            while self.steps < MAX_STEPS:
                pc, right = self.PC, self.right
                self.steps += 1
                try:
                    self.step()
                except Halt as h:
                    if h.msg:
                        h.msg = "%05o%s: %s" % (pc, "п" if right else "л", h.msg)
                    raise
            return "ВЫДИНС не закончился за %d команд" % MAX_STEPS
        except Halt as h:
            return h.msg


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("deck", help="текст описания конфигурации ('-' - стандартный ввод)")
    ap.add_argument("image", help="образ тома 2053, меняется на месте")
    ap.add_argument("-n", "--variant", type=int, default=1,
                    help="номер варианта, 1-63 (по умолчанию 1)")
    ap.add_argument("--dry-run", action="store_true",
                    help="прогнать ВЫДИНС, но образ не менять")
    args = ap.parse_args()
    if not 1 <= args.variant <= 0o77:
        sys.exit("vydins: номер варианта 1-63 (0 - выдача на перфокарты - не поддержана)")

    if args.deck == "-":
        text = sys.stdin.read()
    else:
        with open(args.deck, encoding="utf-8") as f:
            text = f.read()
    words = pack_bytes(deck_to_gost(text))
    if TEXT_ADDR + len(words) > TEXT_END:
        sys.exit("vydins: описание длиннее %d знаков" % ((TEXT_END - TEXT_ADDR) * 6))

    img = Image(args.image)
    m = Machine(img)
    for z, page in zip(CODE_ZONES, (1, 2)):
        m.mem[page * 0o2000:page * 0o2000 + 1024] = img.read(z + ZONE_OFFSET)
    m.mem[TEXT_ADDR:TEXT_ADDR + len(words)] = words
    m.mem[VARIANT_CELL] = args.variant

    err = m.run()
    sys.stdout.flush()
    if err:
        print("vydins: %s" % err, file=sys.stderr)
    if not img.dirty:
        print("vydins: вариант не записан, образ не изменён", file=sys.stderr)
        sys.exit(1)
    zones = ", ".join("%04o" % z for z in sorted(img.dirty))
    if args.dry_run:
        print("vydins: --dry-run, зоны %s в образ не записаны" % zones, file=sys.stderr)
    else:
        img.save()
        print("vydins: %s: записаны зоны %s" % (args.image, zones), file=sys.stderr)
    sys.exit(1 if err else 0)


if __name__ == "__main__":
    main()
