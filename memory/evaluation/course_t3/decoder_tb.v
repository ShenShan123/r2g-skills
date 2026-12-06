`timescale 1ns/1ps
module course_decoder_tb;
  reg en, a, b, c;
  wire [7:0] y;
  integer vector, output_file;
  decoder_3to8 dut(y[7], y[6], y[5], y[4], y[3], y[2], y[1], y[0], a, b, c, en);
  initial begin
    output_file = $fopen("decoder_trace.csv", "w");
    if (output_file == 0) $fatal(1, "cannot open trace");
    $fdisplay(output_file, "vector,y");
    for (vector = 0; vector < 16; vector = vector + 1) begin
      {en, a, b, c} = vector[3:0];
      #1;
      $fdisplay(output_file, "%0d,%b", vector, y);
    end
    $fclose(output_file);
    $finish;
  end
endmodule
