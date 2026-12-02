// Digital propagation delays (ns) at VCC=4.5 V, TA=25 C, CL=50 pF.
// LIMIT selects the datasheet maximum at 25 C instead of the typical value.
`timescale 1ns/1ps
module hc595 #(parameter LIMIT=0) (
    input ser, srclk, rclk, clear_n, oe_n,
    output [7:0] q, output cascade
);
    reg [7:0] shift, driven;
    reg serial_out;
    wire enabled;
    always @(posedge srclk or negedge clear_n) begin
        if (!clear_n) begin
            shift <= 0;
            serial_out <= #(LIMIT ? 35 : 18) 0;
        end else begin
            shift <= {shift[6:0], ser};
            serial_out <= #(LIMIT ? 32 : 17) shift[6];
        end
    end
    always @(posedge rclk) begin
        driven <= #(LIMIT ? 30 : 17) shift;
    end
    assign #(LIMIT ? 30 : 15, LIMIT ? 40 : 23) enabled = ~oe_n;
    assign q = enabled ? driven : 8'bz;
    assign cascade = serial_out;
endmodule

module hc165 #(parameter LIMIT=0) (
    input [7:0] parallel_in, input ser, clk, inhibit, load_n,
    output q, qbar
);
    reg [7:0] stage;
    wire gated_clk = clk | inhibit;
    // Low SH/LD overrides the clock and follows the parallel inputs.
    reg delayed_q;
    always @(negedge load_n) begin
        stage <= parallel_in;
        delayed_q <= #(LIMIT ? 30 : 20) parallel_in[7];
    end
    always @(parallel_in) begin
        if (!load_n) stage <= parallel_in;
    end
    always @(parallel_in[7]) begin
        if (!load_n) delayed_q <= #(LIMIT ? 30 : 15) parallel_in[7];
    end
    always @(posedge gated_clk) begin
        if (load_n) begin
            stage <= {stage[6:0], ser};
            delayed_q <= #(LIMIT ? 30 : 15) stage[6];
        end
    end
    assign q = delayed_q;
    assign qbar = ~delayed_q;
endmodule
