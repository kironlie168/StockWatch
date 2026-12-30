"""Offline regression cases from CD tests/test_attributes.py."""
import datetime as dt
import unittest
import check as cd_check

A = "Z9DEMO0001"
EAN = "0012345678905"
URL = "https://www.amazon.fr/dp/" + A
HTML = """<html lang="fr-FR"><span id="glow-ingress-line2">Paris 75001</span>
<input type="hidden" id="ASIN" value="Z9DEMO0001">
<span id="productTitle">Thé &amp; <b>Café</b></span>
<img id="landingImage" src="https://m.media-amazon.com/images/I/example.jpg">
<div id="newAccordionRow"><div id="corePriceDisplay_desktop_feature_div">
<span class="a-offscreen">19,99 €</span><span class="a-text-price"><span class="a-offscreen">39,80 €</span></span></div>
<div id="availability">En stock</div>
<div>Expéditeur / Vendeur</div><span>Amazon</span>
<div id="deliveryBlockMessage"><span data-csa-c-delivery-time="jeudi 24 décembre">Livraison</span></div>
</div><div id="usedAccordionRow"><div id="priceblock_ourprice">9,90 €</div>
<div id="availability">Rupture de stock</div></div></html>"""
DAY = dt.date(2026, 12, 19)


class PoolRules(unittest.TestCase):
    def test_pool_short_dispatch_and_joint_seller(self):
        task = dict(asin=A, id=5, lease="example", deliveryDays=5)
        def run(page):
            return cd_check.inspect_page(task, URL, page, "", today=DAY)[0]

        phrase = "Disponible pour expédition d'ici 1 à 2 jours"
        page = HTML.replace("En stock", phrase).replace(
            '<div id="availability">', '<input id="add-to-cart-button"><div id="availability">')
        for text in [phrase, phrase + " " + phrase, phrase.replace("'", "’")]:
            self.assertEqual(run(page.replace(phrase, text))["result"], "ok")
        for bad in [page.replace("add-to-cart-button", "disabled-cart"),
                    page.replace("19,99 €", ""), page.replace("jeudi 24 décembre", "inconnue"),
                    page.replace(phrase, phrase + " Indisponible"),
                    page.replace(phrase, phrase + " Il ne reste plus que 1 exemplaire"),
                    page.replace("2 jours", "2 semaines")]:
            self.assertNotEqual(run(bad)["result"], "ok")
        for seller in ["Amazon UK", "Amazon US", "Icoza 🥇", "⚡FLASH TONER⚡"]:
            row = run(page.replace(">Amazon<", ">" + seller + "</span><span>Plans d'assurance<"))
            self.assertEqual(row["result"], "empty")
            self.assertTrue(row["thirdParty"])
        link = '<a href="/gp/help/seller/at-a-glance.html?seller=A1234567890&amp;asin=' + A + '">Stock Commerce</a>'
        linked = page.replace("<span>Amazon</span>", link)
        self.assertEqual(run(linked)["shipper"], "Seller A1234567890")
        for bad in [linked.replace("asin="+A, "asin=Z9DEMO0002"),
                    linked.replace("Expéditeur / Vendeur", "Vendu par"),
                    linked.replace("Stock Commerce", "Amazon 🇫🇷"),
                    linked.replace("Stock Commerce", "Indisponible")]:
            self.assertIn("未确认 Amazon", run(bad)["note"])
