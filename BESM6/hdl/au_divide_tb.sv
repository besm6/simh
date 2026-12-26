// Testbench for au_divide: reads lines "x y q" (hex, 42-bit mantissas) from
// the file given by +vectors=FILE, checks q, reports the mismatch count.
// Run via hdl/run_test.sh.

module au_divide_tb;
    reg  [41:0] x, y, expect_q;
    wire [41:0] q;
    integer     fd, n, total, bad;
    string      path;

    au_divide dut (.x(x), .y(y), .q(q));

    initial begin
        if (!$value$plusargs("vectors=%s", path)) begin
            $display("usage: +vectors=FILE");
            $finish;
        end
        fd = $fopen(path, "r");
        if (fd == 0) begin
            $display("cannot open %s", path);
            $finish;
        end
        total = 0;
        bad = 0;
        while (!$feof(fd)) begin
            n = $fscanf(fd, "%h %h %h\n", x, y, expect_q);
            if (n != 3)
                break;
            #1;
            total = total + 1;
            if (q !== expect_q) begin
                bad = bad + 1;
                if (bad <= 10)
                    $display("MISMATCH x=%h y=%h q=%h expected %h",
                             x, y, q, expect_q);
            end
        end
        $fclose(fd);
        $display("%0d vectors, %0d mismatches", total, bad);
        if (bad != 0 || total == 0)
            $fatal(1, "FAIL");
        $display("PASS");
        $finish;
    end
endmodule
