`timescale 1ns/1ps
module check_gate;
  reg clk = 0, rst_n = 1, halt = 0, sleep = 0, irq = 0;
  wire core, debug_clk, mem_en;
  clk_gated dut(
    .clk(clk), .rst(rst_n), .dbg_halt_flag(halt), .interrupt_i(irq),
    .clk_off_i(sleep), .pc_fsm_en(1'b1), .i2c_prog_clk_en_i(1'b0),
    .program_finish_flag_i(1'b0), .enclk(core), .enclk_dbg(debug_clk),
    .mem_en_o(mem_en)
  );

  task check;
    input [2:0] expected;
    begin
      #2;
      if ({core,debug_clk,mem_en} !== expected) begin
        $display("gate failure t=%t expected=%b actual=%b",$time,expected,{core,debug_clk,mem_en});
        $finish;
      end
    end
  endtask

  initial begin
    #1 rst_n = 0; check(3'b001);
    rst_n = 1; sleep = 1;
    clk = 1; check(3'b111);
    clk = 0; sleep = 0; check(3'b001);
    clk = 1; check(3'b110); // MEM_EN falls, both high pulses must complete
    clk = 0; check(3'b000);
    clk = 1; check(3'b000);
    halt = 1; check(3'b000); // no new rising edge mid-cycle
    clk = 0; check(3'b000);
    clk = 1; check(3'b100); // debug halt overrides core gating only
    halt = 0; check(3'b100);
    clk = 0; irq = 1; check(3'b000);
    clk = 1; check(3'b000);
    clk = 0; irq = 0; check(3'b000);
    clk = 1; check(3'b001);
    clk = 0; check(3'b001);
    clk = 1; check(3'b111);
    $display("gate pass");
    $finish;
  end
endmodule
