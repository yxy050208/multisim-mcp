// Digital source for verifying the two AD7866 probe imports against known words.
// The weak pull-downs give the analyzer defined levels when the outputs are idle.
`timescale 1ns/1ps
module logic_control;
    reg CS, SCLK, a_driver, b_driver;
    tri0 DOUTA, DOUTB;
    assign DOUTA = a_driver;
    assign DOUTB = b_driver;
    integer csv_file, vectors, fields, rate_hz;
    reg [11:0] a_code, b_code;
    reg [2047:0] vector_path;
    realtime period_ns, timestamp_s;

    always @(CS or SCLK or DOUTA or DOUTB)
        if (csv_file) begin
            timestamp_s = $realtime / 1.0e9;
            $fstrobe(csv_file, "%0.12f,%b,%b,%b,%b", timestamp_s, CS, SCLK, DOUTA, DOUTB);
        end

    task send_pair(input [11:0] a, input [11:0] b);
        integer bit_no;
        reg [15:0] left, right;
        begin
            left = {4'h0, a};
            right = {4'h1, b};
            CS = 0;
            #12;
            {a_driver, b_driver} = {left[15], right[15]};
            #28;
            for (bit_no = 15; bit_no >= 0; bit_no = bit_no - 1) begin
                SCLK = 0;
                #12;
                if (bit_no > 0)
                    {a_driver, b_driver} = {left[bit_no-1], right[bit_no-1]};
                #13 SCLK = 1;
                #25;
            end
            CS = 1;
            {a_driver, b_driver} = 2'bzz;
            #(period_ns - 840);
        end
    endtask

    initial begin
        if (!$value$plusargs("rate_hz=%d", rate_hz)) rate_hz = 20000;
        if (rate_hz <= 0 || rate_hz > 1000000) $fatal(1, "Invalid pair rate");
        period_ns = 1.0e9 / rate_hz;
        csv_file = $fopen("digital.csv", "w");
        if (!csv_file) $fatal(1, "Cannot open digital.csv");
        $fdisplay(csv_file, "Time [s],CS,SCLK,DOUTA,DOUTB");
        $dumpfile("digital.vcd");
        $dumpvars(0, CS, SCLK, DOUTA, DOUTB);
        #1 CS = 1;
        SCLK = 1;
        {a_driver, b_driver} = 2'bzz;
        #99;
        if ($value$plusargs("vectors=%s", vector_path)) begin
            vectors = $fopen(vector_path, "r");
            if (!vectors) $fatal(1, "Cannot open vector file");
            fields = $fscanf(vectors, "%h %h", a_code, b_code);
            while (fields == 2) begin
                send_pair(a_code, b_code);
                fields = $fscanf(vectors, "%h %h", a_code, b_code);
            end
            if (!$feof(vectors) || fields == 1) $fatal(1, "Expected two hex payloads per pair");
            $fclose(vectors);
        end else begin
            send_pair(12'h001, 12'hffe);
            send_pair(12'h800, 12'h7ff);
            send_pair(12'h5a3, 12'hc69);
            send_pair(12'hfed, 12'h123);
        end
        $fclose(csv_file);
        $finish;
    end
endmodule
