`timescale 1ns/1ps
`include "./system_defines/senior_defines.vh"
module bridge;
  localparam NOP = 32'h81000000;
  reg clk = 0, rst_n = 1, fetch = 0;
  reg show_startup, image_ready = 0, p1_valid = 0;
  reg [31:0] pm[0:1407];
  wire [31:0] instruction;
  reg [23:0] dm0[0:65535], dm1[0:65535];
  // External RAM uses a validity mask to avoid clearing 128K words on reset.
  reg [65535:0] valid0, valid1;
  wire [23:0] q0, q1, delayed0, delayed1;
  reg [15:0] peripheral[0:31];
  wire [15:0] pc, a0, a1, sd;
  wire [23:0] w0, w1;
  wire en0, en1, we0, we1, swe, sleep, butterfly;
  wire [4:0] sa;
  wire external_sr = sa == 13 || sa == 17 || sa >= 20;
  wire [2:0] op;
  wire [47:0] operand, corrected;
  wire [5:0] lead, exponent;
  wire [14:0] lut;
  spec_cmp math_unit(
    .clk(clk), .rst(rst_n), .ctr_dsp(op), .dain_dsp(operand),
    .ctr_drc(3'd0), .ctr_nr(3'd0), .ctr_sc(3'd0), .ctr_agco(3'd0),
    .dain_drc(48'd0), .dain_nr(48'd0), .dain_sc(48'd0), .dain_agco(48'd0),
    .lut_result(lut), .lut_rectf_bit(exponent), .rectd_result(corrected), .lead_locat(lead)
  );
  wire core_clk, debug_clk, mem_en, halted;
  clk_gated gates(
    .clk(clk), .rst(rst_n), .dbg_halt_flag(halted), .interrupt_i(1'b0),
    .clk_off_i(sleep), .pc_fsm_en(1'b1), .i2c_prog_clk_en_i(1'b0),
    .program_finish_flag_i(1'b0), .enclk(core_clk), .enclk_dbg(debug_clk), .mem_en_o(mem_en)
  );
  dsp_core cpu(
    .clk_org(clk), .clk_i(core_clk), .clk_i_dbg(debug_clk), .dbg_halt_flag(halted), .reset_i(rst_n),
    .jtag_tck_i(1'b0), .jtag_trst_i(1'b0), .jtag_tdi_i(1'b0), .jtag_tms_i(1'b0),
    .xdm0_data_o_dbg(24'd0), .xdm1_data_o_dbg(24'd0),
    .xdm0_rd_ready_dbg(1'b0), .xdm1_rd_ready_dbg(1'b0),
    .int_req_i(1'b0), .ise_i(16'd0), .boot_finish_flag(rst_n),
    .pm_addr_o(pc), .pm_data_i(instruction), .pm_en_i(mem_en),
    .spr_adr_o(sa), .spr_wren_o(swe), .spr_dat_o(sd),
    .periph_spr_dat_i(external_sr ? peripheral[sa] : 16'd0), .clk_off_p3_o(sleep),
    .dm0_addr_o(a0), .dm0_data_o(w0), .dm0_wr_en_o(we0), .dm0_mem_en_o(en0),
    .dm1_addr_o(a1), .dm1_data_o(w1), .dm1_wr_en_o(we1), .dm1_mem_en_o(en1),
    .dm0_data_unr_i(q0), .dm1_data_unr_i(q1), .butterfly_mem_en_o(butterfly),
    .dm0_data_i(delayed0), .dm1_data_i(delayed1),
    .ctr_dsp(op), .data_to_spec_cmp(operand), .lead_locat(lead),
    .lut_reslt(lut), .lut_bit(exponent), .rectd_reslt(corrected)
  );

  `include "memory.vh"

  // A zero address is also the reset value. Only associate P1 with code
  // after the memory clock has sampled an address from the loaded image.
  always @(posedge core_clk) p1_valid <= rst_n && image_ready && mem_en;

  integer i, count, kind, addr, file, rc;
  reg [31:0] value;
  task tick;
    begin #5 clk = 1; #5 clk = 0; #1; end
  endtask
  // Pack in display order. One write for all 68 registers on the common
  // all-known path. Binary fallback keeps partial X/Z nibbles lossless.
  wire [767:0] gprs;
  wire [191:0] upper_sr;
  genvar r;
  generate
    for (r=0;r<32;r=r+1) begin: pack_r
      assign gprs[767-24*r -: 24] = cpu.register_file.theRF[r];
    end
    for (r=20;r<32;r=r+1) begin: pack_sr
      assign upper_sr[16*(32-r)-1 -: 16] = peripheral[r];
    end
  endgenerate
  wire [1503:0] registers = {
    gprs, cpu.MAC.acr0_sig,cpu.MAC.acr1_sig,cpu.MAC.acr2_sig,cpu.MAC.acr3_sig,
    cpu.agu.ar_rf[0],cpu.agu.ar_rf[1],cpu.agu.ar_rf[2],cpu.agu.ar_rf[3],cpu.agu.sp,
    cpu.agu.btm.rf[0],cpu.agu.top.rf[0],cpu.agu.stp.rf[0],
    cpu.agu.btm.rf[1],cpu.agu.top.rf[1],cpu.agu.stp.rf[1],
    cpu.agu.bitrev_reg,cpu.ALU.spr_fl0_extra_store,cpu.mac_o_flags,cpu.alu_o_flags,peripheral[13],
    cpu.loop_counter.loopn_reg,cpu.loop_counter.loopb_reg,cpu.loop_counter.loope_reg,peripheral[17],
    cpu.MAC.acr0_sig[55:48],cpu.MAC.acr1_sig[55:48],
    cpu.MAC.acr2_sig[55:48],cpu.MAC.acr3_sig[55:48],upper_sr
  };
  // Optional debugger sideband. Sample enables BEFORE the active edge;
  // values come from the ordinary post-edge snapshot, including X/Z.
  integer track_writes;
  wire [4:0] rd = cpu.id_o_rf_ctrl`RF_WRITE_REG_SEL;
  wire [4:0] rd_dm = cpu.id_o_rf_ctrl`RF_WRITE_REG_SEL_DM;
  wire [4:0] rd_e1 = cpu.id_o_rf_ctrl_E1`RF_WRITE_REG_SEL;
  wire e1_write = cpu.condition_check_ff_E1 && cpu.id_o_rf_ctrl_E1`RF_WRITE_REG_EN;
  wire late_port = (cpu.instruction_decoder.pipeline_logic.pipeline_type_p6 == `ID_E2_PIPE)
                   && cpu.instruction_decoder.pipeline_logic.E2_write_at_p6_p6;
  wire conv_selected = cpu.instruction_decoder.pipeline_logic.pipeline_type_p5 == `ID_CONV_PIPE;
  reg [1:0] conv_delay = 0;
  reg [31:0] wr5 = 0, wr6 = 0;
  reg [3:0] acr_write = 0;
  reg conv_write = 0;
  always @(posedge core_clk) begin
    if (track_writes) begin
      conv_delay <= {conv_delay[0], conv_selected};
      conv_write <= conv_delay[1];
      wr5 <= 0;
      wr6 <= 0;
      acr_write <= 0;
      if (fetch && !halted) begin
        // Respect register_file's arbitration when E1 and P6 coincide.
        if (cpu.condition_check_ff && cpu.id_o_rf_ctrl`RF_WRITE_REG_EN) begin
          if (e1_write && rd_e1 == rd) ;
          else if (late_port) wr6[rd] <= 1;
          else wr5[rd] <= 1;
        end
        if (cpu.condition_check_ff && cpu.id_o_rf_ctrl`RF_WRITE_REG_EN_DM && rd != rd_dm)
          wr5[rd_dm] <= 1;
        if (e1_write && ((rd_e1 != rd_dm) || rd_e1 == 0)) wr5[rd_e1] <= 1;
        if (cpu.MAC.condition_check_i) begin
          if (cpu.MAC.ctrl_c2`MAC_HACR0 || cpu.MAC.ctrl_c2`MAC_LACR0) acr_write[0] <= 1;
          if (cpu.MAC.ctrl_c2`MAC_HACR1 || cpu.MAC.ctrl_c2`MAC_LACR1) acr_write[1] <= 1;
          if (cpu.MAC.ctrl_c2`MAC_HACR2 || cpu.MAC.ctrl_c2`MAC_LACR2) acr_write[2] <= 1;
          if (cpu.MAC.ctrl_c2`MAC_HACR3 || cpu.MAC.ctrl_c2`MAC_LACR3) acr_write[3] <= 1;
        end
      end
    end
  end
  task snapshot;
    begin
      if (!fetch)
        $display("B %b %0d %b %b",rst_n,cpu.pc_fsm.state,image_ready,p1_valid);
      report_memory;
      // Data and control buses after the edge. These are not write enables.
      $display("T %h %h %b %b %b %b %b %b %b %b %b %b %b",
               cpu.program_counter.pc_addr_reg, cpu.pm_addr_ff,
               cpu.instruction_decoder.pipeline_logic.pipeline_type_p3,
               cpu.instruction_decoder.pipeline_logic.pipeline_type_p4,
               cpu.instruction_decoder.pipeline_logic.pipeline_type_p5,
               cpu.instruction_decoder.pipeline_logic.pipeline_type_p6,
               late_port, cpu.condition_check, cpu.condition_check_p5,
               cpu.selected_op_a, cpu.selected_op_b, cpu.alu_data_bus_unr, cpu.mac_data_bus_unr);
      if (track_writes && (wr5 || wr6 || acr_write))
        $display("W %h %h %h %h",wr5,wr6,conv_write ? 4'd0 : acr_write,conv_write ? acr_write : 4'd0);
      $write("S %h %h %b %b %h",pc,cpu.pm_addr_c2,cpu.nopmux_sel,sleep,cpu.pm_inst_bus);
      if (^registers === 1'bx) $display(" B%b",registers);
      else $display(" H%h",registers);
      $fflush();
    end
  endtask

  task startup_stop;
    begin
      if (show_startup) begin
        snapshot;
        rc=$fscanf(32'h80000000,"%d",count);
        while (rc==1 && count == -1) begin
          dump_banks;
          rc=$fscanf(32'h80000000,"%d",count);
        end
        if (rc!=1 || count!=1) $finish;
      end
    end
  endtask

  initial begin
    track_writes = $test$plusargs("track_writes");
    show_startup = $test$plusargs("startup");
    for(i=0;i<32;i=i+1) peripheral[i]=0;
    #1 rst_n=0;
    if (show_startup) begin
      #1; // settle asynchronous reset before the first rising edge
      startup_stop;
    end
    repeat(3) begin tick; startup_stop; end
    rst_n=1;
    tick; // s15 -> s16, keep the boot NOP
    // Both memory models are uninitialized until the same preload point.
    for(i=0;i<1408;i=i+1) pm[i]=NOP;
    valid0 = 0;
    valid1 = 0;
    if ($test$plusargs("x_dm")) begin
      valid0 = {65536{1'b1}};
      valid1 = {65536{1'b1}};
    end else
      for(i=0;i<1536;i=i+1) begin dm0[i]=0; dm1[i]=0; end
    file=$fopen("image.txt","r");
    if (!file) $finish;
    while ($fscanf(file,"%d %h %h",kind,addr,value)==3) begin
      case(kind)
        0: pm[addr]=value;
        1: begin dm0[addr]=value; valid0[addr]=1; end
        2: begin dm1[addr]=value; valid1[addr]=1; end
        3: cpu.register_file.theRF[addr]=value;
      endcase
    end
    $fclose(file);
`ifndef ASIP_FAST
    preload_banks;
`endif
    image_ready=1;
    startup_stop;
    tick; // s16 -> s0, SRAM samples address 0
    startup_stop;
    tick; // instruction 0 reaches decode
    fetch=1; #1;
    snapshot;
    forever begin
      rc=$fscanf(32'h80000000,"%d",count);
      if (rc!=1 || count==0) $finish;
      if (count == -1) dump_banks;
      else repeat(count) begin tick; snapshot; end
    end
  end
endmodule
