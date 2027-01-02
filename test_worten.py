import worten, es_wattr, es_wcheck
from datetime import date
asin='B00007EEA4'
html=f"""<span id="glow-ingress-line2">Portugal</span><input id="ASIN" value="{asin}"><span id="productTitle">Sample product</span><img id="landingImage" src="https://m.media-amazon.com/images/I/example.jpg"><div id="corePriceDisplay_desktop_feature_div"><span class="a-offscreen">19,99 €</span></div><div id="merchant-info">Vendido y enviado por Amazon.es</div><div id="availability">En stock</div><div id="deliveryBlockMessage">Entrega el 21 de diciembre</div>"""+" "*5100
def parse(r,doc=html):
 return worten.parse(r,asin,[r.offer_url(asin),'Product',doc,['ASIN: '+asin+' 配送: AMZ'],[[],[]]],5,date(2026,12,19))

import time, unittest, lab
from unittest.mock import Mock

class TestWorten(unittest.IsolatedAsyncioTestCase):
    def test_rules(self):
        for r in (es_wcheck,es_wattr):
            d=parse(r)
            self.assertEqual((d['fulfillment'],d['price'],d['delivery']),('AMZ',19.99,1))
            self.assertEqual(parse(r,html.replace("21 de","29 de"))["delivery"],0)
            self.assertEqual(parse(r,html.replace("En stock","Actualmente no disponible"))["stock"],0)
            other="B00007EEA5"
            result=worten.parse(r,asin,[r.offer_url(other),"Product",html.replace(asin,other),[],[[],[]]],5,date.today())
            self.assertIn(other,result["note"])
            with self.assertRaises(lab.Halt):
                parse(r,html.replace("Portugal","France"))
            with self.assertRaises(lab.Halt):
                worten.parse(r,asin,[r.offer_url(asin),"Captcha",html,[],[[],[]]],5,date.today())

    async def test_both_queues(self):
        for attr in (False,True):
            cli=Mock(shop="WT3")
            q=worten.Queue(cli,attr)
            def reply(**kw):
                return dict(ok=True,shop="WT3",**kw)
            task=dict(id=1,asin=asin,lease="abc") if attr else dict(id=1,asin=asin,attempt=3)
            cli.call.side_effect=[reply(protocol=2,site="ES",shipTo="PT",delivery_days=5,server_time="2026-12-19 12:00:00"),
                                  reply(task=task),reply(result=dict(ok=1,failed=0,rejected=0) if attr else dict(updated=1))]
            q.probe()
            t=q.call("claim",{})["task"]
            row=dict(asin=asin,result="ok",_detail=parse(q.rules))
            await q.report(t,row,time.monotonic()+300,None)
            q.finish()
            self.assertEqual(cli.call.call_count,3)
            op,body=cli.call.call_args.args
            self.assertEqual((op,body["kind"],row["result"]),("worten","collect" if attr else "check","ok"))
            item=body['item']
            self.assertTrue(item['amazonDispatch'])
            self.assertEqual((item["ship_to"],item['site'],item["price"]),("PT","ES",19.99))
            self.assertTrue(item.get('lease' if attr else 'receipt'))
            self.assertFalse(q.pending)

    def test_visible_country(self):
        self.assertTrue(worten.is_portugal(["Enviar a Portugal"]))
        for labels in ([],["España"],["Portugal","Madrid"],["Portugal / España"]):
            self.assertFalse(worten.is_portugal(labels))

    async def test_failed_business_receipt_is_not_transport(self):
        cli=Mock(shop="WT3")
        q=worten.Queue(cli,True)
        q.pending.add("1")
        cli.call.return_value=dict(ok=True,shop="WT3",result=dict(ok=0,failed=1,rejected=0))
        row=dict(asin=asin,result="ok",_detail={"note":"新品库存未确认"})
        await q.report(dict(asin=asin,id=1,lease="abcd"),row,time.monotonic()+300,None)
        self.assertEqual(row["outcome"],"business")

    def test_reject(self):
        with self.assertRaises(ValueError):
            worten.Queue(Mock(shop='CD1'),False)
        with self.assertRaises(ValueError):
            worten.Queue(Mock(shop='WT3'),True).call("claim",{})

    async def test_saved_country_requires_reload(self):
        async with lab.async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome",headless=True)
            try:
                p = await browser.new_page()
                doc = '''<meta charset=utf-8><span id=glow-ingress-line2>España</span>
                <span id=contextualIngressPtLabel_deliveryShortLine hidden>España</span>
                <button id=nav-global-location-popover-link>change</button>
                <select id=GLUXCountryList><option value=ES>España</option><option value=PT>Portugal</option></select>
                <button id=GLUXConfirmClose onclick="localStorage.pt=document.querySelector('select').value">OK</button>
                <script>if(localStorage.pt==='PT')document.querySelector('span').textContent='Portugal'</script>'''
                await p.route("**/*", lambda r:r.fulfill(content_type='text/html',body=doc))
                self.assertEqual(await worten.locate(p),"已设置并复核")
                self.assertEqual(await worten.locate(p),"已沿用")
                doc = doc.split('<script>')[0]
                with self.assertRaises(lab.Halt):
                    await worten.locate(p)
            finally:
                await browser.close()

    async def test_diagnostic_preserves_retry_protocol(self):
        for attr in (True,False):
            client=Mock(shop="WT3")
            q=worten.Queue(client,attr)
            q.pending.add("1")
            result=dict(ok=0,failed=1,rejected=0) if attr else dict(failed=1)
            client.call.return_value=dict(shop="WT3",ok=True,result=result)
            reason="网络 · 商品页网络加载失败 · ERR_CONNECTION_RESET"
            row=dict(asin=asin,result="error",readDiagnostic=reason)
            await q.report(dict(id=1,asin=asin,attempt=1,lease="abc"),row,time.monotonic()+300,None)
            item=client.call.call_args.args[1]["item"]
            self.assertFalse(item["ok"])
            self.assertFalse(item.get("missingPurchase") or item.get("missingPage"))
            self.assertEqual(item["readDiagnostic"],reason)
            self.assertEqual(row["note"],reason)
            if attr:
                self.assertEqual(item["note"],"页面打不开（网络或超时）")
                self.assertEqual(item["readTrace"],["-"])
            else:
                self.assertIn("ERR_CONNECTION_RESET",item["note"])
