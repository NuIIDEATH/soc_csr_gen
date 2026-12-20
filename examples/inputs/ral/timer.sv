`include "offsets.svh"
package timer_pkg;
  import uvm_pkg::*;

  class period_reg extends uvm_reg;
    rand uvm_reg_field period;
    function new(string name="period_reg");
      super.new(name, 32, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      period = new("period");
      period.configure(this, 16, 0, "RW", 0, 100, 1, 1, 0);
    endfunction
  endclass

  class timer_block extends uvm_reg_block;
    period_reg channel[2];
    uvm_reg_map apb;
    function new(string name="timer_block");
      super.new(name, UVM_NO_COVERAGE);
    endfunction
    virtual function void build();
      int offset = `TIMER_BASE;
      apb = create_map("apb", 0, 4, UVM_LITTLE_ENDIAN);
      foreach (channel[i]) begin
        channel[i] = new($sformatf("channel%0d", i));
        channel[i].configure(this);
        channel[i].build();
        apb.add_reg(channel[i], offset, "RW");
        offset += 4;
      end
    endfunction
  endclass
endpackage
