// Batch reference. No bridge.v, memory.vh or interactive simulator protocol.
`include "./system_defines/senior_defines.vh"
`timescale 1ns/1ps
module dsp_top_tb;
  reg clk = 0, rst_n = 1;
  reg [5:0] pins = 0;
  reg [5:0] driven = 0, last_pins = 0;
  wire [2:0] op;
  wire [47:0] operand, result;
  wire [5:0] lead, exponent;
  wire [14:0] lut;
  dsp_top dut(
    .clk(clk), .reset(rst_n), .low_bat_warning(1'b0),
    .tck_i(1'b0), .tdi_i(1'b0), .tms_i(1'b0), .trst_i(1'b0),
    .sda_in(1'b1), .gpio_1_in(16'd0), .t0(1'b0), .timer_clk_off_i(1'b0),
    .pfi(1'b0), .int0_n(~driven[0]), .int1_n(~driven[1]), .int2(driven[2]),
    .int3_n(~driven[3]), .int4(driven[4]), .int5_n(~driven[5]), .wdti(1'b0), .rxd_in(1'b1),
    .extr_dm0_datai(24'bx), .extr_dm1_datai(24'bx),
    .extr_dm0_data_unr_i(24'bx), .extr_dm1_data_unr_i(24'bx),
    .asic_spr_dat_i(16'd0), .ms_reg_i(2'd0), .wait_for_boot_reg_i(2'd0),
    .boot_clk_div_reg_i(2'd0), .i2c_prog_clk_en_i(1'b0), .i2c_prog_start_i(1'b0),
    .lsad_data_i(8'd0), .vcbat_mux_dff_i(1'b0),
    .ctr_dsp(op), .data_to_spec_cmp(operand), .lead_locat(lead),
    .lut_reslt(lut), .lut_bit(exponent), .rectd_reslt(result)
  );
  spec_cmp math_unit(
    .clk(clk), .rst(rst_n), .ctr_dsp(op), .dain_dsp(operand),
    .ctr_drc(3'd0), .ctr_nr(3'd0), .ctr_sc(3'd0), .ctr_agco(3'd0),
    .dain_drc(48'd0), .dain_nr(48'd0), .dain_sc(48'd0), .dain_agco(48'd0),
    .lut_result(lut), .lut_rectf_bit(exponent), .rectd_result(result), .lead_locat(lead)
  );

  integer fd, i, cycle, limit, events_only, boot_fd = 0;
  integer stimulus, edges = 0, last_edges;
  always @(posedge dut.enclk) edges <= edges + 1;
  // Simulation-only IRQ delivery option. Drive only the two interface nets
  // during a guarded transaction. Leave the controller, core and RAM intact.
  localparam PASS = 0, DEFER = 1, OFFER = 2, ACCEPT = 3, IN_SERVICE = 4;
  integer guard_irq, guard_state, queue_irq;
  reg [3:0] held_src, sampled_src;
  reg return_clear = 0, sampled_ack = 0, sampled_req = 0;
  wire controller_busy = dut.interrupt_unit.iip0 | dut.interrupt_unit.iip1 |
                         dut.interrupt_unit.iip2;
  // Classify actual issued transfers. The PC controller returns to s0 when
  // its sequencing is complete, including short REP and branch flush cycles.
  wire pc_idle = dut.dsp_core.pc_fsm.state == 0;
  wire [`PFC_CTRL_WIDTH-1:0] control = dut.dsp_core.id_o_pc_fsm_ctrl;
  reg [1:0] issued_flow = 0;
  wire [1:0] flow = pc_idle ? 2'd0 : issued_flow;
  // IRQ entry itself writes DM1 through the same AGU as the butterfly.
  // The reservation can outlive a branch, so track it independently.
  wire butterfly_busy = dut.dsp_core.butterfly_period;
  wire hold_irq = return_clear || flow != 0 || butterfly_busy ||
                  (queue_irq && (!pc_idle || dut.int_clr));

  // Optional edge queue upstream of dsp_top. Keep the external input and
  // the actual controller stimulus separate. Only one edge may be in transit.
  integer pending[0:5];
  reg in_flight = 0;
  task drive_edges;
    integer p, winner;
    begin
      driven = 0;
      winner = -1;
      for (p=0; p<6; p=p+1)
        if (pins[p] && !last_pins[p]) pending[p] = pending[p] + 1;
      last_pins = pins;
      if (!in_flight && !dut.int_ack && !dut.int_req && !dut.int_clr &&
          !return_clear && !dut.interrupt_unit.iip2 && !dut.interrupt_unit.iip1 &&
          dut.interrupt_unit.intflag_reg[12:7] == 0) begin
        // Lower pin number wins a tie. Only high may preempt a low ISR.
        for (p=5; p>=0; p=p-1)
          if (pending[p] != 0 && dut.interrupt_unit.intpriority_reg[12-p]) winner = p;
        if (winner < 0 && !dut.interrupt_unit.iip0)
          for (p=5; p>=0; p=p-1)
            if (pending[p] != 0) winner = p;
        if (winner >= 0) begin
          driven[winner] = 1;
          pending[winner] = pending[winner] - 1;
          in_flight = 1;
        end
      end
    end
  endtask
  always @(posedge dut.enclk) begin
    if (pc_idle) begin
      if (dut.int_req || dut.int_ack) issued_flow <= 0;
      else if (control`PFC_REPEAT_X || control`PFC_REPEAT_2X || control`PFC_REPEAT_XX)
        issued_flow <= 2;
      else if (control`PFC_JUMP && !control`PFC_RET) issued_flow <= 1;
      else if (control`PFC_RET && !dut.dsp_core.instruction_decoder.int_clr_decoded)
        issued_flow <= 3; // ordinary RET only, not RETI
      else issued_flow <= 0;
    end
    return_clear <= dut.int_clr;
    sampled_req <= dut.int_req;
    sampled_src <= dut.int_src;
    sampled_ack <= dut.int_ack;
  end
  task deliver_irq;
    begin
      case (guard_state)
        PASS: begin
          if (dut.mem_en && dut.int_req && !dut.int_ack && hold_irq) begin
            held_src = dut.int_src;
            force dut.int_req = 1'b0;
            guard_state = DEFER;
          end else if (sampled_req && !sampled_ack && dut.int_ack && !dut.int_req) begin
            // The core already started ACK. Preserve the accepted transaction
            // even if the controller dropped its level at this same edge.
            held_src = sampled_src;
            force dut.int_src = held_src;
            force dut.int_req = 1'b1;
            guard_state = ACCEPT;
          end
        end
        DEFER: if (!hold_irq && dut.mem_en) begin
          force dut.int_src = held_src;
          force dut.int_req = 1'b1;
          guard_state = OFFER;
        end
        OFFER: if (dut.int_ack) guard_state = ACCEPT;
        ACCEPT: if (sampled_ack && sampled_req) begin
          release dut.int_src;
          if (controller_busy) begin
            release dut.int_req;
            guard_state = PASS;
          end else begin
            // With a withdrawn level the controller cannot inhibit re-entry.
            // Keep this single source masked until the core retires its ISR.
            force dut.int_req = 1'b0;
            guard_state = IN_SERVICE;
          end
        end
        IN_SERVICE: ; // released before sampling the next arbitration below
      endcase
    end
  endtask
  reg [23:0] regs[0:31];
  // Capture enabled memory transactions on the input side of the RAMs.
  reg [1:0] valid, wr;
  reg [15:0] a0, a1;
  reg [23:0] d0, d1;
  // Capture clear strobes BEFORE the controller clock. A simultaneous edge
  // wins over a clear, so the registered flag may never change level.
  reg [5:0] flag_clear = 0;
  task tick;
    begin
      #5;
      flag_clear = {dut.interrupt_unit.ie0_clr, dut.interrupt_unit.ie1_clr, 4'b0} |
                   (dut.interrupt_unit.intflag_wr ? ~dut.interrupt_unit.spr_dat_i[12:7] : 6'b0);
      valid = {dut.dm1_mem_en | dut.dm1_wr_en, dut.dm0_mem_en | dut.dm0_wr_en};
      wr = {dut.dm1_wr_en, dut.dm0_wr_en};
      a0 = dut.dm0_addr;
      a1 = dut.dm1_addr;
      d0 = dut.dm0_datao;
      d1 = dut.dm1_datao;
      clk = 1;
      #5 clk = 0;
      // Split the usual settle time without changing clock or pin timing.
      if ((guard_irq || queue_irq) && stimulus != 0 && cycle > 0 && edges != last_edges) begin
        if (queue_irq && sampled_ack && !dut.int_ack) in_flight = 0;
        if (guard_state == IN_SERVICE && return_clear) begin
          release dut.int_req;
          guard_state = PASS;
        end
        #0.5;
        deliver_irq;
        #0.5;
      end else #1;
    end
  endtask

  // Sample the ungated controller even while the core clock is stopped.
  task sample_irq;
    begin
      $fwrite(fd,"%0d %h %0d %h %h %b %h %b %b",cycle,pins,edges-last_edges,
              dut.pm_addr,dut.dsp_core.pm_addr_c2,dut.dsp_core.nopmux_sel,
              dut.dsp_core.pm_inst_bus,dut.clk_off_p3_o,dut.mem_en);
      $fwrite(fd," %h %h %h %b %h %h %b %b %h %h",
              dut.interrupt_unit.inten_reg,dut.interrupt_unit.intpriority_reg,
              dut.interrupt_unit.intflag_reg[12:7],dut.int_req,dut.int_src,dut.ise,
              dut.int_ack,dut.int_clr,
              {dut.interrupt_unit.iip2,dut.interrupt_unit.iip1,dut.interrupt_unit.iip0},
              dut.dsp_core.agu.sp);
      if (edges != last_edges && valid[1] !== 1'b0 && valid[1] !== 1'b1)
        $fwrite(fd," x 0 0");
      else if (edges != last_edges && valid[1])
        $fwrite(fd," %h %h %h",wr[1] ? 2'd2 : 2'd1,a1,wr[1] ? d1 : dut.dm1_data_unr);
      else $fwrite(fd," 00 0 0");
      for(i=0;i<8;i=i+1) $fwrite(fd," %h",dut.dsp_core.register_file.theRF[i]);
      $fwrite(fd," %h %b %h",flow,butterfly_busy,flag_clear);
      if (guard_irq || queue_irq) $fwrite(fd," %h",guard_state[2:0]);
      if (queue_irq) $fwrite(fd," %h",driven);
      $fdisplay(fd,"");
      last_edges = edges;
    end
  endtask

  task sample;
    begin
      $fwrite(fd,"%0d %h %h %b %b %h %h %b %b %b %b %b",cycle,
              dut.pm_addr,dut.dsp_core.pm_addr_c2,dut.dsp_core.nopmux_sel,
              dut.clk_off_p3_o,dut.dsp_core.pm_inst_bus,dut.pm_data,
              dut.dm0_data_unr,dut.dm1_data_unr,dut.dm0_datai,dut.dm1_datai,dut.mem_en);
      for(i=0;i<32;i=i+1) $fwrite(fd," %b",dut.dsp_core.register_file.theRF[i]);
      $fwrite(fd," %b %b %b %b",dut.dsp_core.MAC.acr0_sig,dut.dsp_core.MAC.acr1_sig,
              dut.dsp_core.MAC.acr2_sig,dut.dsp_core.MAC.acr3_sig);
      for(i=0;i<4;i=i+1) $fwrite(fd," %b",dut.dsp_core.agu.ar_rf[i]);
      $fwrite(fd," %b",dut.dsp_core.agu.sp);
      for(i=0;i<2;i=i+1)
        $fwrite(fd," %b %b %b",dut.dsp_core.agu.btm.rf[i],dut.dsp_core.agu.top.rf[i],
                dut.dsp_core.agu.stp.rf[i]);
      $fwrite(fd," %b %b %b %b %b",dut.dsp_core.agu.bitrev_reg,
              {dut.dsp_core.ALU.spr_fl0_extra_store,dut.dsp_core.mac_o_flags,dut.dsp_core.alu_o_flags},
              dut.dsp_core.loop_counter.loopn_reg,dut.dsp_core.loop_counter.loopb_reg,
              dut.dsp_core.loop_counter.loope_reg);
      $fwrite(fd," %b",valid);
      if (valid[0]) $fwrite(fd," %b %h %b",wr[0],a0,wr[0] ? d0 : dut.dm0_data_unr);
      if (valid[1]) $fwrite(fd," %b %h %b",wr[1],a1,wr[1] ? d1 : dut.dm1_data_unr);
      $fdisplay(fd,"");
    end
  endtask

  // Optional side trace; keep the existing CLK 0 replay format intact.
  task sample_boot;
    begin
      if (boot_fd)
        $fdisplay(boot_fd,"%b %0d %h %h %h %h %h %h %h",rst_n,dut.dsp_core.pc_fsm.state,
                  dut.pm_addr,dut.dsp_core.program_counter.pc_addr_reg,
                  dut.dsp_core.pm_addr_ff,dut.dsp_core.pm_addr_c2,
                  dut.dsp_core.pm_inst_bus,dut.pm_data,dut.dsp_core.register_file.theRF[3]);
    end
  endtask

  initial begin
    if (!$value$plusargs("cycles=%d",limit)) $finish;
    if ($test$plusargs("startup")) boot_fd = $fopen("startup.trace","w");
    events_only = $test$plusargs("events_only");
    guard_irq = $test$plusargs("guard_irq");
    queue_irq = $test$plusargs("queue_irq");
    for (i=0; i<6; i=i+1) pending[i] = 0;
    guard_state = PASS;
    cycle = 0;
    stimulus = 0;
    if ($test$plusargs("irq")) begin
      stimulus = $fopen("pins.hex","r");
      if (!stimulus) $finish;
    end
    fd = $fopen("reference.trace","w");
    if (!fd) $finish;
    // Skip I2C boot. Let dsp_top generate clocks and select memory itself.
    force dut.pc_fsm_en = 1'b1;
    force dut.pm_wr_en = 1'b0;
    force dut.boot_finish_flag = 1'b0;
    force dut.pm_data_sel = 32'h81000000;
    #1 rst_n = 0;
    if (boot_fd) begin #1; sample_boot; end
    repeat (3) begin tick; sample_boot; end
    rst_n = 1;
    force dut.boot_finish_flag = 1'b1;
    tick;
    $readmemh("pm0.hex",dut.mem.pm0248x32.pm0.mem_array,0,127);
    $readmemh("pm1.hex",dut.mem.pm0248x32.pm1.mem_array,0,127);
    $readmemh("pm2.hex",dut.mem.pm0248x32.pm2.mem_array,0,127);
    $readmemh("pm3.hex",dut.mem.pm0248x32.pm3.mem_array,0,127);
    $readmemh("pm4.hex",dut.mem.pm0248x32.pm4.mem_array,0,127);
    $readmemh("pm5.hex",dut.mem.pm0248x32.pm5.mem_array,0,127);
    $readmemh("pm6.hex",dut.mem.pm0248x32.pm6.mem_array,0,127);
    $readmemh("pm7.hex",dut.mem.pm0248x32.pm7.mem_array,0,127);
    $readmemh("pm8.hex",dut.mem.pm0248x32.pm8.mem_array,0,127);
    $readmemh("pm9.hex",dut.mem.pm0248x32.pm9.mem_array,0,127);
    $readmemh("pm10.hex",dut.mem.pm0248x32.pm10.mem_array,0,127);
    $readmemh("dm0_0.hex",dut.mem.dm02kx24.dm0.mem_array,0,255);
    $readmemh("dm0_1.hex",dut.mem.dm02kx24.dm1.mem_array,0,255);
    $readmemh("dm0_2.hex",dut.mem.dm02kx24.dm2.mem_array,0,255);
    $readmemh("dm0_3.hex",dut.mem.dm02kx24.dm3.mem_array,0,255);
    $readmemh("dm0_4.hex",dut.mem.dm02kx24.dm4.mem_array,0,255);
    $readmemh("dm0_5.hex",dut.mem.dm02kx24.dm5.mem_array,0,255);
    $readmemh("dm1_0.hex",dut.mem.dm12kx24.dm0.mem_array,0,255);
    $readmemh("dm1_1.hex",dut.mem.dm12kx24.dm1.mem_array,0,255);
    $readmemh("dm1_2.hex",dut.mem.dm12kx24.dm2.mem_array,0,255);
    $readmemh("dm1_3.hex",dut.mem.dm12kx24.dm3.mem_array,0,255);
    $readmemh("dm1_4.hex",dut.mem.dm12kx24.dm4.mem_array,0,255);
    $readmemh("dm1_5.hex",dut.mem.dm12kx24.dm5.mem_array,0,255);
    $readmemh("regs.hex",regs,0,31);
    for(i=0;i<32;i=i+1) dut.dsp_core.register_file.theRF[i] = regs[i];
    sample_boot;
    tick;
    sample_boot;
    tick;
    release dut.pm_data_sel;
    #1;
    if (boot_fd) $fclose(boot_fd);
    last_edges = edges;
    for(cycle=0;cycle<=limit;cycle=cycle+1) begin
      if(cycle>0) begin
        if (stimulus != 0) begin
          if ($fscanf(stimulus,"%h",pins) != 1) $finish;
          if (queue_irq) drive_edges;
          else driven = pins;
        end
        tick;
      end
      if (stimulus != 0) begin
        sample_irq;
      end
      else if (!events_only) sample;
      else begin
        if (valid[0]) $fdisplay(fd,"%0d 0 %b %h %h",cycle,wr[0],a0,wr[0] ? d0 : dut.dm0_data_unr);
        if (valid[1]) $fdisplay(fd,"%0d 1 %b %h %h",cycle,wr[1],a1,wr[1] ? d1 : dut.dm1_data_unr);
      end
    end
    if (stimulus != 0) $fclose(stimulus);
    if (events_only) $fdisplay(fd,"END %0d",limit);
    $fclose(fd);
    $finish;
  end
endmodule
