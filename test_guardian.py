import asyncio
import unittest
from unittest.mock import patch

import guardian
import live
import runner
import store
from test_live import Ctx, Fake, cfg


class Guardian(unittest.IsolatedAsyncioTestCase):
    def test_partial_frames(self):
        b = bytearray(guardian.DOWN+guardian.SIZE)
        for key in (guardian.UP, guardian.DOWN):
            guardian.write(b,key,dict(state="待机"))
            self.assertEqual(guardian.read(b,key),dict(state="待机"))
            b[key+8] ^= 1
            self.assertIsNone(guardian.read(b,key))

    def test_recovery(self):
        p = dict(job=14,config=dict(limit=0),inflight=0,state="standby")
        snap = dict(host="test",at=2,payload=p)
        self.assertEqual(guardian.recovery(snap,True,3)["config"],p["config"])
        self.assertIsNone(guardian.recovery(snap,False,3))
        self.assertIsNone(guardian.recovery(snap,True,6))
        for state in ("idle","paused","protected","cooldown","stopping","busy"):
            p["state"]=state
            self.assertNotIn("config",guardian.recovery(snap,True,3) or {})
        p.update(state="running",inflight=1)
        self.assertTrue(guardian.recovery(snap,True,3)["protected"])
        p.update(inflight=0,config=dict(limit=20))
        self.assertNotIn("config",guardian.recovery(snap,True,3) or {})

    async def test_no_resume_during_claim(self):
        db = store.History(":memory:")
        self.addCleanup(db.conn.close)
        ctl = runner.Control()
        ctl.guard_memory = bytearray(3)
        pace = runner.Pace(6)
        seen = []
        client = Fake()
        def call(op, body):
            seen.append(ctl.guard_memory[0])
            if len(seen)>2:
                ctl.stop.set()
            return dict(task=None, paused=False)
        client.call = call
        def emit(k,v):
            if k=="standby" and v:
                seen.append(ctl.guard_memory[0])
                pace.next = 0
        j = live.create(db,"CD1",dict(cfg,slots=1,rpm=6),0)
        with patch.object(runner,"Pace",return_value=pace):
            await asyncio.wait_for(live.pump(db,j,ctl,emit,Ctx(),client),2)
        self.assertEqual(seen,[0,1,0,0])
