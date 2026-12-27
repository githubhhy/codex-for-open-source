// Included by bridge.v. The default path uses the actual ASIP storage hierarchy.
// Both modes share the same stand-in for external DM at and above 0x0800.
wire internal0 = a0[15:11] == 0;
wire internal1 = a1[15:11] == 0;
wire ce0 = (en0 || butterfly) && internal0;
wire ce1 = (en1 || butterfly) && internal1;
wire [31:0] pm_bus;
wire [23:0] early0, early1, normal0, normal1;

`ifdef ASIP_FAST
  // Independent, flat reference for the implemented banks. The RF models
  // drive the NEW word onto Q on writes. Disabled ports hold their output.
  reg [31:0] fetched, pm_reg;
  reg [23:0] rf0, rf1, data0, data1;
  always @(posedge core_clk) begin
    if (mem_en) fetched <= pc[10:0] < 1408 ? pm[pc[10:0]] : 0;
    if (ce0) begin
      if (a0 >= 1536) rf0 <= 0;
      else begin
        if (we0) dm0[a0] <= w0;
        rf0 <= we0 ? w0 : dm0[a0];
      end
    end
    if (ce1) begin
      if (a1 >= 1536) rf1 <= 0;
      else begin
        if (we1) dm1[a1] <= w1;
        rf1 <= we1 ? w1 : dm1[a1];
      end
    end
  end
  // Match tb_memories' registered outputs during reset. The SRAM words
  // and unregistered outputs remain unknown until written or read.
  always @(posedge core_clk or negedge rst_n) begin
    if (!rst_n) begin
      pm_reg <= 0;
      data0 <= 0;
      data1 <= 0;
    end else if (!halted) begin
      pm_reg <= fetched;
      data0 <= rf0;
      data1 <= rf1;
    end
  end
  assign pm_bus = pm_reg;
  assign early0 = rf0;
  assign early1 = rf1;
  assign normal0 = data0;
  assign normal1 = data1;
`else
  tb_memories mem(
    .clk_i(core_clk), .reset_i(rst_n), .dbg_halt_flag(halted),
    .mem_en_i(mem_en), .xpm_addr_i(pc), .xpm_data_i(32'd0),
    .xpm_wr_en_i(1'b0), .xpm_data_o(pm_bus),
    .dm0_mem_en_i_normal(ce0), .dm1_mem_en_i_normal(ce1),
    .xdm0_addr_i_normal(a0), .xdm0_data_i_normal(w0), .xdm0_wr_en_i_normal(we0),
    .xdm1_addr_i_normal(a1), .xdm1_data_i_normal(w1), .xdm1_wr_en_i_normal(we1),
    .xdm0_data_o_normal(normal0), .xdm1_data_o_normal(normal1),
    .dm0_data_unr_o(early0), .dm1_data_unr_o(early1),
    .xdm0_addr_i_dbg(16'd0), .xdm1_addr_i_dbg(16'd0),
    .xdm0_data_i_dbg(24'd0), .xdm1_data_i_dbg(24'd0),
    .xdm0_wr_en_i_dbg(1'b0), .xdm1_wr_en_i_dbg(1'b0),
    .dm0_mem_en_i_dbg(1'b0), .dm1_mem_en_i_dbg(1'b0)
  );

  // Preload exactly once before fetch. No hierarchical writes during execution.
  task preload_banks;
    integer k;
    begin
      for(k=0;k<128;k=k+1) begin
        mem.pm0248x32.pm0.mem_array[k] = pm[0+k];
        mem.pm0248x32.pm1.mem_array[k] = pm[128+k];
        mem.pm0248x32.pm2.mem_array[k] = pm[256+k];
        mem.pm0248x32.pm3.mem_array[k] = pm[384+k];
        mem.pm0248x32.pm4.mem_array[k] = pm[512+k];
        mem.pm0248x32.pm5.mem_array[k] = pm[640+k];
        mem.pm0248x32.pm6.mem_array[k] = pm[768+k];
        mem.pm0248x32.pm7.mem_array[k] = pm[896+k];
        mem.pm0248x32.pm8.mem_array[k] = pm[1024+k];
        mem.pm0248x32.pm9.mem_array[k] = pm[1152+k];
        mem.pm0248x32.pm10.mem_array[k] = pm[1280+k];
      end
      for(k=0;k<256;k=k+1) begin
        mem.dm02kx24.dm0.mem_array[k] = dm0[0+k];
        mem.dm02kx24.dm1.mem_array[k] = dm0[256+k];
        mem.dm02kx24.dm2.mem_array[k] = dm0[512+k];
        mem.dm02kx24.dm3.mem_array[k] = dm0[768+k];
        mem.dm02kx24.dm4.mem_array[k] = dm0[1024+k];
        mem.dm02kx24.dm5.mem_array[k] = dm0[1280+k];
        mem.dm12kx24.dm0.mem_array[k] = dm1[0+k];
        mem.dm12kx24.dm1.mem_array[k] = dm1[256+k];
        mem.dm12kx24.dm2.mem_array[k] = dm1[512+k];
        mem.dm12kx24.dm3.mem_array[k] = dm1[768+k];
        mem.dm12kx24.dm4.mem_array[k] = dm1[1024+k];
        mem.dm12kx24.dm5.mem_array[k] = dm1[1280+k];
      end
    end
  endtask
`endif

// dsp_top.v uses separate registered selectors for the early and normal ports.
reg sel0, sel1, sel0_d, sel1_d;
reg [23:0] ext0, ext1, ext0_d, ext1_d;
always @(posedge core_clk) begin
  sel0 <= !rst_n || internal0;
  sel1 <= !rst_n || internal1;
  sel0_d <= !rst_n || sel0;
  sel1_d <= !rst_n || sel1;
  if ((en0 || butterfly) && !internal0) begin
    if (we0) begin dm0[a0] <= w0; valid0[a0] <= 1; end
    ext0 <= we0 ? w0 : (valid0[a0] ? dm0[a0] : 24'd0);
  end
  if ((en1 || butterfly) && !internal1) begin
    if (we1) begin dm1[a1] <= w1; valid1[a1] <= 1; end
    ext1 <= we1 ? w1 : (valid1[a1] ? dm1[a1] : 24'd0);
  end
  ext0_d <= ext0;
  ext1_d <= ext1;
end
assign q0 = sel0 ? early0 : ext0;
assign q1 = sel1 ? early1 : ext1;
assign delayed0 = sel0_d ? normal0 : ext0_d;
assign delayed1 = sel1_d ? normal1 : ext1_d;
assign instruction = fetch ? pm_bus : NOP;

// Read the stored data itself, independent of bus tracing. No clock or writes.
task dump_banks;
  integer fd, k;
  begin
    fd = $fopen("banks.bin","w");
    if (!fd) $finish;
`ifdef ASIP_FAST
    for(k=0;k<1536;k=k+1) $fdisplay(fd,"%b",dm0[k]);
    for(k=0;k<1536;k=k+1) $fdisplay(fd,"%b",dm1[k]);
`else
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm0.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm1.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm2.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm3.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm4.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm02kx24.dm5.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm0.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm1.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm2.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm3.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm4.mem_array[k]);
    for(k=0;k<256;k=k+1) $fdisplay(fd,"%b",mem.dm12kx24.dm5.mem_array[k]);
`endif
    $fclose(fd);
    $display("DUMP");
    $fflush();
  end
endtask

// Latch the request before the edge updates the CPU. Read the actual Q port
// after settling, not a Python shadow or the array used for initialisation.
reg log0, log1, write0, write1;
reg [15:0] addr0, addr1;
reg [23:0] bus0, bus1;
always @(posedge core_clk) begin
  log0 <= fetch && (en0 || we0);
  log1 <= fetch && (en1 || we1);
  write0 <= we0;
  write1 <= we1;
  addr0 <= a0;
  addr1 <= a1;
  bus0 <= w0;
  bus1 <= w1;
  if (swe && external_sr) peripheral[sa] <= sd;
end

task report_memory;
  begin
    if (log0) $display("M 0 %b %h %b",write0,addr0,write0 ? bus0 : q0);
    if (log1) $display("M 1 %b %h %b",write1,addr1,write1 ? bus1 : q1);
    $display("P %h %b %b %b %b %b",pm_bus,q0,q1,delayed0,delayed1,mem_en);
  end
endtask
