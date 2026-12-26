// BESM-6 mantissa division (АД, opcode 016) as done by the arithmetic unit,
// unrolled into combinational logic.  Bit-exact equivalent of au_divide() in
// besm6_arith.c and au_mantissa_div() in tools/b6div.py; algorithm and the
// sheets of ТО ИЫ1 700 000 ТО-3 part IV it follows: doc/division.md.
//
// Non-restoring division with a carry-save remainder (sums S, carries C).
// Only remainder bits 41-39 are resolved each step (РСУД/РПУД/РУД).  The
// action (subtract divisor, add it, or shift only) is chosen from those
// bits and the previous action (table 4.4).  Quotient digits go to a
// positive (РОМ) and a negative (ВРУ) component, 42 bits each (41 plus an
// extra rounding bit).  The result is РОМ - ВРУ with the special rounding of
// sheet 102, so exact divisions are exact.
//
// Ports use the AU 42-bit two's complement mantissa (bits 42 and 41 are both
// sign bits; bit n of the ТО is index n-1 here).  The divisor must be
// normalized.  The quotient is in the same format, |q| <= 2; normalization
// and the exponent are left to the caller.
//
// Test: hdl/run_test.sh (Verilator) compares against tools/b6div.py.

module au_divide (
    input  wire [41:0] x,       // dividend mantissa
    input  wire [41:0] y,       // divisor mantissa, normalized
    output reg  [41:0] q        // quotient mantissa
);
    localparam [1:0] ACT_MINUS = 2'd0,  // -ЧВР: subtract divisor, digit +1
                     ACT_PLUS  = 2'd1,  // +ЧВР: add divisor, digit -1
                     ACT_SHIFT = 2'd2;  // shift only, digit 0

    integer     i;
    reg [38:0]  s2, c2;         // carry-save remainder, shifted left: bits 39..1
    reg [37:0]  lo_s, lo_c;     // new carry-save part: bits 38..1
    reg [38:0]  sm;             // sums of the 3-row addition, bits 39..1
    reg [39:0]  cr;             // carries of it (shifted) plus inject, bits 40..1
    reg [41:0]  yv;             // divisor code fed to the adder
    reg [2:0]   sud;            // РСУД: bits 41,40,39
    reg [1:0]   pud;            // РПУД: bits 40,39
    reg [1:0]   rud;            // РУД: resolved bits 40,39 of the remainder
    reg [2:0]   tsum;
    reg [1:0]   act;
    reg         zu_plus;        // ЗУ+ЧВР: previous action was +ЧВР
    reg         yneg, a, b, t39, t40;
    reg [41:0]  pos, neg;       // РОМ, ВРУ (with the extra bit in bit 1)
    reg         pe, ne, p1, n1, dpr, r1;

    always @* begin
        yneg = y[40];
        // R0 = X/2: bits 41-39 on РСУД, the rest single-row on СМ.  The
        // shifted carry-save code is X itself; its lowest bit is kept.
        s2      = x[38:0];
        c2      = 39'b0;
        sud     = {x[41], x[40], x[39]};
        pud     = 2'b0;
        rud     = {x[40], x[39]};
        zu_plus = !x[40] && yneg;               // sheet 100
        pos     = 42'b0;
        neg     = 42'b0;
        lo_s = 38'b0; lo_c = 38'b0; sm = 39'b0; cr = 40'b0; yv = 42'b0;
        a = 1'b0; b = 1'b0; t39 = 1'b0; t40 = 1'b0;

        for (i = 0; i < 42; i = i + 1) begin
            // Table 4.4: first sign 0 repeats the previous action; otherwise
            // the sign is the carry out of resolved bits 40,39; code I,II is
            // unknown sign, shift only.
            tsum = {1'b0, sud[1:0]} + {1'b0, pud};
            if (!sud[2])
                act = zu_plus ? ACT_PLUS : ACT_MINUS;
            else if (tsum == 3'd3)
                act = ACT_SHIFT;
            else
                act = (tsum[2] != yneg) ? ACT_MINUS : ACT_PLUS;
            zu_plus = (act == ACT_PLUS);
            pos = {pos[40:0], act == ACT_MINUS};
            neg = {neg[40:0], act == ACT_PLUS};

            if (act == ACT_SHIFT) begin
                // РСУД 41,40 = 1; bits 39 and 38 of the carry-save code are
                // added without the divisor, carries to РПУД 40, 39 (bit 38
                // fitted to the Диспак constant Е'Е-10', see division.md).
                a    = s2[38];
                b    = c2[38];
                sud  = {2'b11, a ^ b};
                pud  = {a & b, 1'b0};
                a    = s2[37];
                b    = c2[37];
                pud[0] = a & b;
                lo_s = {a ^ b, s2[36:0]};
                lo_c = {1'b0, c2[36:0]};
            end else begin
                // +ЧВР: divisor as is; -ЧВР: inverted, 1 into bit 1
                yv  = (act == ACT_PLUS) ? y : ~y;
                sm  = s2 ^ c2 ^ yv[38:0];
                cr  = {(s2 & c2) | (s2 & yv[38:0]) | (c2 & yv[38:0]),
                       act == ACT_MINUS};
                // Sum bit 39 to РСУД, carries out of bits 39 and 38 to
                // РПУД; bits 41,40 are the shifted РУД plus the divisor.
                t39 = rud[0];
                t40 = rud[1];
                sud = {t40 ^ yv[40] ^ (t39 & yv[39]), t39 ^ yv[39], sm[38]};
                pud = {cr[39], cr[38]};
                lo_s = sm[37:0];
                lo_c = cr[37:0];
            end
            rud = sud[1:0] + pud;               // resolved bits 40,39
            s2  = {lo_s, 1'b0};
            c2  = {lo_c, 1'b0};
        end

        // Quotient = РОМ + inverted ВРУ + ДПР, plus rounding 1 into 1рРС2
        pe  = pos[0];
        ne  = neg[0];
        p1  = pos[1];
        n1  = neg[1];
        dpr = pe | (!ne & !pe) | (!p1 & ne & !n1);
        r1  = pe & (n1 | p1);
        q   = {1'b0, pos[41:1]} + ~{1'b0, neg[41:1]} + {41'b0, dpr} + {41'b0, r1};
    end
endmodule
