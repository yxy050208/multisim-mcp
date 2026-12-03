// Board transactions are driven and observed at J1. The two extra instances
// expose the control pins that have fixed straps on the physical fixture.
`timescale 1ns/1ps
module tb #(parameter LIMIT=0, WIDTH=8);
    reg serial=0, sclk=0, latch=0, load_n=1, read_clk=0;
    wire q, qbar, low_qbar;
    wire [WIDTH-1:0] data;
    fixture #(LIMIT) board(serial, sclk, latch, load_n, read_clk, q, qbar, data, low_qbar);
    reg [WIDTH-1:0] previous;
    integer transactions=0, reads_before=0, reads_after=0;

    // Check board stimulus at connector edges. These checks are explicit
    // because simulators need not implement Verilog specify timing checks.
    time serial_change=0, shift_edge=0, bus_change=0, load_start=0, load_end=0;
    always @(serial) serial_change=$time;
    always @(posedge sclk) begin
        if ($time-serial_change < 20) $fatal(1,"SER setup below 20 ns");
        shift_edge=$time;
    end
    always @(posedge latch)
        if ($time-shift_edge < 15) $fatal(1,"SRCLK to RCLK setup below 15 ns");
    always @(data) begin
        if (load_start && $time-load_start < 5) $fatal(1,"parallel hold below 5 ns");
        bus_change=$time;
    end
    always @(negedge load_n) begin
        if ($time-bus_change < 20) $fatal(1,"parallel setup below 20 ns");
        load_start=$time;
    end
    always @(posedge load_n) begin
        if (load_start && $time-load_start < 16) $fatal(1,"load pulse below 16 ns");
        load_end=$time;
    end
    always @(posedge read_clk)
        if ($time-load_end < 16) $fatal(1,"load release to CLK below 16 ns");

    task automatic read_word(input [WIDTH-1:0] expected, input tail);
        integer bit_no;
        reg tap_mismatch;
        tap_mismatch=0;
        #50 load_n=0;
        #50 load_n=1;
        for (bit_no=WIDTH-1; bit_no>=0; bit_no=bit_no-1) begin
            #50;
            if ({q,qbar} !== {expected[bit_no],~expected[bit_no]})
                $fatal(1,"readback mismatch word=%h bit=%0d",expected,bit_no);
            if (WIDTH==16 && bit_no>=8 && low_qbar !== ~expected[bit_no-8])
                tap_mismatch=1;
            read_clk=1;
            #50 read_clk=0;
        end
        if (tap_mismatch) $fatal(1,"low-byte diagnostic tap mismatch word=%h",expected);
        #50;
        if ({q,qbar} !== {tail,~tail}) $fatal(1,"cascade mismatch");
    endtask

    task automatic transfer(input [WIDTH-1:0] word_in);
        integer bit_no;
        for (bit_no=WIDTH-1; bit_no>=0; bit_no=bit_no-1) begin
            serial=word_in[bit_no];
            #50 sclk=1;
            #50 sclk=0;
            if (transactions && data !== previous)
                $fatal(1,"storage changed before latch");
        end
        if (WIDTH==16 && transactions) begin
            read_word(previous, word_in[WIDTH-1]);
            reads_before=reads_before+1;
        end
        #50 latch=1;
        #50 latch=0;
        if (data !== word_in) $fatal(1,"parallel mismatch word=%h bus=%h",word_in,data);
        read_word(word_in, word_in[WIDTH-1]);
        reads_after=reads_after+1;
        previous=word_in;
        transactions=transactions+1;
    endtask

    reg d=1, sc=0, rc=0, clear_n=1, oe_n=0;
    wire [7:0] parallel_out;
    wire cascade;
    hc595 #(LIMIT) probe595(d,sc,rc,clear_n,oe_n,parallel_out,cascade);
    reg [7:0] parallel_in=8'h00;
    reg clk=0, inhibit=0, ld=1;
    wire sample, inverse;
    hc165 #(LIMIT) probe165(parallel_in,1'b0,clk,inhibit,ld,sample,inverse);
    time launched;
    task automatic elapsed(input integer delay_ns, input string path);
        if ($time-launched != delay_ns) $fatal(1,"%s delay %0d, expected %0d ns",path,$time-launched,delay_ns);
        $display("DELAY %s %0d ns",path,$time-launched);
    endtask

    integer i;
    string waveform;
    initial begin
        if ($value$plusargs("vcd=%s",waveform)) begin
            $dumpfile(waveform);
            $dumpvars(0,tb);
        end
        #100 clear_n=0;
        #60 clear_n=1;
        repeat (7) begin #50 sc=1; #50 sc=0; end
        #50 launched=$time; sc=1;
        @(posedge cascade); elapsed(LIMIT ? 32 : 17,"595_SRCLK_to_QHprime");
        #50 sc=0;
        #50 launched=$time; rc=1;
        @(parallel_out); elapsed(LIMIT ? 30 : 17,"595_RCLK_to_Q");
        if (parallel_out !== 8'hff) $fatal(1,"595 latch");
        #50 rc=0;
        #50 launched=$time; clear_n=0;
        @(negedge cascade); elapsed(LIMIT ? 35 : 18,"595_clear_to_QHprime");
        if (parallel_out !== 8'hff) $fatal(1,"clear affected storage");
        #50 launched=$time; oe_n=1;
        @(parallel_out); elapsed(LIMIT ? 40 : 23,"595_disable");
        if (parallel_out !== 8'bz) $fatal(1,"595 did not release all outputs");
        #50 launched=$time; oe_n=0;
        @(parallel_out); elapsed(LIMIT ? 30 : 15,"595_enable");
        if (parallel_out !== 8'hff) $fatal(1,"595 lost stored data");
        #50 rc=1;
        #50;
        if (parallel_out !== 0) $fatal(1,"cleared shift stage did not latch");

        parallel_in=8'h80;
        #50 launched=$time; ld=0;
        @(posedge sample); elapsed(LIMIT ? 30 : 20,"165_load_to_QH");
        #50 launched=$time; parallel_in=0;
        @(negedge sample); elapsed(LIMIT ? 30 : 15,"165_H_to_QH");
        #50 parallel_in=8'h40;
        #50 ld=1;
        #50 launched=$time; clk=1;
        @(posedge sample); elapsed(LIMIT ? 30 : 15,"165_CLK_to_QH");
        #50 inhibit=1;
        #50 clk=0; #50 clk=1; #50 clk=0; #50;
        if ({sample,inverse} !== 2'b10) $fatal(1,"inhibit failed");
        inhibit=0;
        #50 inhibit=1; // rising INH with CLK low is an active clock edge
        #50;
        if ({sample,inverse} !== 2'b01) $fatal(1,"inhibit clock edge failed");

        if ($test$plusargs("short_setup")) begin
            serial=1;
            #5 sclk=1;
            #50 $fatal(1,"missed intentional setup violation");
        end
        if (WIDTH==8) begin
            for (i=0;i<256;i=i+1) transfer(i[7:0]);
        end else begin
            transfer(16'h0000); transfer(16'hffff);
            transfer(16'haaaa); transfer(16'h5555);
            transfer(16'h0080); transfer(16'h0100); transfer(16'h0180); transfer(16'ha53c);
            for (i=0;i<16;i=i+1) begin
                transfer(16'h0001 << i);
                transfer(~(16'h0001 << i));
            end
            $display("READS before=%0d after=%0d",reads_before,reads_after);
        end
        $display("PASS %0d board words, corner=%0d",transactions,LIMIT);
        $finish;
    end
    initial #1000000 $fatal(1,"timeout waiting for a transition");
endmodule
