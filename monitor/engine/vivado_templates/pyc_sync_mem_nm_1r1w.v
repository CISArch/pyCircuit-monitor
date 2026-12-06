// Vivado-synthesizable 1R1W specialization (auto_perf backend preprocess).
// Same semantics as the generic templated version for R_PORTS=W_PORTS=1;
// avoids the nested memory part-select that Vivado rejects.
module pyc_sync_mem_nm #(
  parameter ADDR_WIDTH = 64,
  parameter DATA_WIDTH = 64,
  parameter DEPTH = 1024,
  parameter R_PORTS = 1,
  parameter W_PORTS = 1,
  parameter READ_MODE = 0
) (
  input                               clk,
  input  [R_PORTS-1:0]                rens,
  input  [R_PORTS*ADDR_WIDTH-1:0]     raddrs,
  output reg [R_PORTS*DATA_WIDTH-1:0] rdatas,
  input  [W_PORTS-1:0]                wvalids,
  input  [W_PORTS*ADDR_WIDTH-1:0]     waddrs,
  input  [W_PORTS*DATA_WIDTH-1:0]     wdatas,
  input  [W_PORTS*((DATA_WIDTH+7)/8)-1:0] wstrbs
);
  localparam STRB_WIDTH = (DATA_WIDTH + 7) / 8;
  reg [DATA_WIDTH-1:0] mem [0:DEPTH-1];
  reg [DATA_WIDTH-1:0] wtmp;
  integer i;
  wire [ADDR_WIDTH-1:0] waddr = waddrs[0 +: ADDR_WIDTH];
  wire [ADDR_WIDTH-1:0] raddr = raddrs[0 +: ADDR_WIDTH];

  always @(posedge clk) begin
    if (wvalids[0]) begin
      wtmp = mem[waddr];
      for (i = 0; i < STRB_WIDTH; i = i + 1)
        if (wstrbs[i])
          wtmp[8*i +: 8] = wdatas[8*i +: 8];
      mem[waddr] <= wtmp;
    end
    if (rens[0])
      rdatas[DATA_WIDTH-1:0] <=
        ((READ_MODE == 0) && wvalids[0] && (waddr == raddr)) ? wtmp : mem[raddr];
  end
endmodule
