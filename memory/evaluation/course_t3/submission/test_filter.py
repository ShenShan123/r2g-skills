import unittest
from my_method import decide

def sample(keys):
    return {"target":{"family":"logic","diagnostic":{"check":"wrong_output_value","selector_tests":keys}},
            "experience":{"mechanism":"duplicate_selection_key","design_family":"logic"}}

class Test(unittest.TestCase):
    def test_duplicate(self):
        self.assertTrue(decide(sample(["a==1","a == 1"]))[0])
    def test_operand(self):
        self.assertFalse(decide(sample(["a==1","b==1"]))[0])
    def test_unknown(self):
        self.assertFalse(decide({})[0])
    def test_switch(self):
        self.assertTrue(decide(sample([]),"off")[0])
        self.assertTrue(decide(sample([]),"family")[0])
        self.assertFalse(decide(sample([]))[0])
    def test_clock(self):
        d={"check":"clock_event","bare_or_falling_clk":True}
        x={"target":{"diagnostic":d},"experience":{"mechanism":"clock_edge"}}
        self.assertTrue(decide(x)[0])
        d["bare_or_falling_clk"]=False
        self.assertFalse(decide(x)[0])
    def test_missing_predicate(self):
        self.assertFalse(decide(sample(["==","=="]))[0])
    @unittest.expectedFailure
    def test_equivalent_literals(self):
        # Artificial example: no constant folding in the lexical rule.
        self.assertTrue(decide(sample(["a==2'b01","a==2'd1"]))[0])

if __name__=="__main__":
    unittest.main(verbosity=2)
