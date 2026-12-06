"""Load the property's sponsorship assets into Salesforce as Products with list prices in the standard Price Book.

    SF_TARGET_ORG=prospector uv run python salesforce/seed_assets.py

Products and price books are how Salesforce turns "what are we selling?" into an opportunity amount: a deal's value
comes from the assets added to it (opportunity products), so the pipeline reflects the valuation, not a guess.
Idempotent: products are matched on their code, prices updated in place. Prices are illustrative (USD, per year).
"""

from brand_prospector.salesforce import Salesforce, connect

ASSETS = [
    ("DCA-NAME", "Stadium naming rights", 2_500_000, "Naming rights to the arena and its exterior signage, per year"),
    ("DCA-FP-TECH", "Founding partner: technology", 450_000, "Category exclusivity, app and screen integration, per year"),
    ("DCA-FP-HOSP", "Founding partner: hospitality", 350_000, "Category exclusivity, hospitality branding, per year"),
    ("DCA-FP-MOB", "Founding partner: mobility", 400_000, "Category exclusivity, transport and parking branding, per year"),
    ("DCA-LED", "LED ribbon boards", 120_000, "In-bowl LED exposure across all events, per season"),
    ("DCA-APP", "Stadium app placement", 60_000, "Placement in the stadium app, per season"),
    ("DCA-SUITE", "Hospitality suite", 85_000, "A branded 20-seat suite for all events, per season"),
    ("DCA-YOUTH", "Youth football programme partner", 75_000, "Presenting partner of the community youth programme, per year"),
]

sf = Salesforce(connect())
v = sf.base
pb = sf.one("SELECT Id FROM Pricebook2 WHERE IsStandard = true")
sf._ok(sf.http.patch(f"{v}/sobjects/Pricebook2/{pb}", json={"IsActive": True}))
for code, name, price, desc in ASSETS:
    pid = sf.one(f"SELECT Id FROM Product2 WHERE ProductCode = '{code}'")
    fields = {"Name": name, "ProductCode": code, "Description": desc, "IsActive": True}
    if pid:
        sf._ok(sf.http.patch(f"{v}/sobjects/Product2/{pid}", json=fields))
    else:
        pid = sf._ok(sf.http.post(f"{v}/sobjects/Product2", json=fields))["id"]
    pbe = sf.one(f"SELECT Id FROM PricebookEntry WHERE Pricebook2Id = '{pb}' AND Product2Id = '{pid}'")
    if pbe:
        sf._ok(sf.http.patch(f"{v}/sobjects/PricebookEntry/{pbe}", json={"UnitPrice": price, "IsActive": True}))
    else:
        sf._ok(sf.http.post(f"{v}/sobjects/PricebookEntry", json={"Pricebook2Id": pb, "Product2Id": pid, "UnitPrice": price, "IsActive": True}))
    print(f"{code:<12} {name:<36} ${price:>12,.0f}")
