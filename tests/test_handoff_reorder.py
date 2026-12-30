import json, os, pathlib, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
class HandoffReorderTest(unittest.TestCase):
    def test_router_aliases_and_env_router_entry(self):
        from tmuxweb import handoff_context as hc
        import plugins.translate.provider as provider
        with patch.object(provider, "default_route", return_value={"key":"x"}), \
             patch.dict(os.environ, {"TMUXWEB_HANDOFF_MODELS": json.dumps(
                 {"Custom GLM":{"router":True,"model":"glm-5.3"},
                  "Bad":{"router":True,"model":"../etc"},
                  "Https":{"url":"https://example.invalid/v1/chat/completions","model":"m","key_env":"K"}}), "K":"v"}):
            opts=hc.options()
        self.assertEqual([opts[a]["model"] for a in list(opts)[:3]],
                         ["deepseek-flash","deepseek-v4-pro","glm-5.3"])
        self.assertEqual(opts["Custom GLM"],{"host":"APIRouter","model":"glm-5.3","router":True})
        self.assertNotIn("Bad",opts); self.assertIn("Https",opts)
    def test_web_order_target_bottom_bounded_create(self):
        html=(ROOT/"web/index.html").read_text()
        dialog=html[html.index('id="handoff-dialog"'):html.index('id="session-dialog"')]
        self.assertLess(dialog.index('id="handoff-mode"'),dialog.index('id="handoff-request"'))
        self.assertLess(dialog.index('id="handoff-review"'),dialog.index('id="handoff-target-row"'))
        self.assertIn("#handoff-target{max-height:9rem",html)
        js=(ROOT/"web/assets/chat-handoff.js").read_text()
        self.assertIn("handoff-create-target",js); self.assertIn("target.size=6",js)
        console=(ROOT/"web/assets/console-app.js").read_text()
        self.assertIn("state.handoffCreate",console)
    def test_ios_order_target_bottom_bounded_create(self):
        s=(ROOT/"clients/ios/TmuxWeb/Views/HandoffView.swift").read_text()
        self.assertLess(s.index('Picker("交接方式"'),s.index('Text("交接请求")'))
        self.assertLess(s.index('"预览交接"'),s.index('panePicker(title: "目标会话"'))
        self.assertIn("limit: 8",s); self.assertIn("NewSessionView(",s)
        self.assertIn("adoptCreatedTarget",s)
    def test_create_target_gate_contract(self):
        # Compile blocker: the custom init must accept and
        # assign requireAgent (default false keeps ordinary
        # shell creation available; handoff passes true).
        manage=(ROOT/"clients/ios/TmuxWeb/Views/SessionManageView.swift").read_text()
        self.assertIn("requireAgent: Bool = false",manage)
        self.assertLess(manage.index("requireAgent: Bool = false"),
                        manage.index("onCreated: ((String?) -> Void)? = nil"))
        self.assertIn("self.requireAgent = requireAgent",manage)
        self.assertIn("if requireAgent && agent.isEmpty",manage)
        ios=(ROOT/"clients/ios/TmuxWeb/Views/HandoffView.swift").read_text()
        self.assertIn("requireAgent: true",ios)
        self.assertIn("createGateActive",ios)
        self.assertIn("awaitingCreatedTarget = true",ios)
        self.assertIn('targetId = ""',ios)  # cleared on create success
        self.assertIn("generation == createGeneration",ios)
        self.assertIn("explicitTargetSelection",ios)
        self.assertIn("suppressAutoSelect: createGateActive",ios)
        js=(ROOT/"web/assets/chat-handoff.js").read_text()
        self.assertIn("pendingCreate",js)
        self.assertIn("else if(id==='target'&&pendingCreate)select.value='';",js)
        self.assertIn("review.disabled = !!pendingCreate",js)
        self.assertIn("info?.cancelled",js)
        console=(ROOT/"web/assets/console-app.js").read_text()
        self.assertIn("cb(null,{cancelled:true})",console)
        self.assertIn("findCreated",console)  # delayed exact session+host
        self.assertIn("sourceInfo:",console)  # source host/path default
        self.assertNotIn("openSessionDialog(hostId,first?.path",console)
if __name__=="__main__": unittest.main()
