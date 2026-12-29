"""Exercise the candidate static site on a phone-sized browser with isolated test data."""
import argparse
import functools
import json
import os
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

STAFF = "00000000-0000-4000-8000-000000000001"
OUTLET = "00000000-0000-4000-8000-000000000002"
DAY = "2026-12-09"
bills = [
    dict(id=str(i), bill_no=i, outlet_id=OUTLET, total=200, payment_method="Split",
         created_at=date, ozane_sale_items=[], ozane_sale_payments=[
             {"method": "Cash", "amount": 75}, {"method": "UPI", "amount": 125}])
    for i, date in enumerate(["2026-12-10T03:00:00Z", DAY+"T03:00:00Z"], 1)
]


def test_mobile(browser, url):
    ctx = browser.new_context(viewport={"width": 360, "height": 780}, is_mobile=True,
                              has_touch=True, locale="en-US", timezone_id="America/Los_Angeles",
                              service_workers="block", permissions=["geolocation"],
                              geolocation={"latitude": 11.25, "longitude": 75.78, "accuracy": 5})
    ctx.add_init_script("""localStorage.setItem('sb-ndpivpdbzkqtmlpgzonu-auth-token',JSON.stringify({
      access_token:'fixture',refresh_token:'fixture',expires_at:Date.now()/1000+3600,
      user:{id:'%s',email:'staff@example.invalid',user_metadata:{}}}))""" % STAFF)
    shifts, actions, sale_requests = [], [], []
    role = "salesman"

    def respond(route):
        u = urlparse(route.request.url)
        if u.hostname == "127.0.0.1":
            return route.continue_()
        if u.hostname != "ndpivpdbzkqtmlpgzonu.supabase.co":
            return route.abort()
        table = u.path.split("/")[-1]
        single = "vnd.pgrst.object" in route.request.headers.get("accept", "")
        data = None if single else []
        if table == "ozane_accounts":
            account = {"role": role, "active": True}
            data = account if single else [account]
        elif table == "ozane_outlets":
            data = [{"id": OUTLET, "display_name": "Test outlet", "active": True}]
        elif table == "ozane_stock_progress":
            data = [{"outlet_id": OUTLET, "listed": 2, "counted": 2, "alerts": 2}]
        elif table == "ozane_salesman_today":
            data=dict(net_sales=300,upi_net=300,cash_sales=0,cash_refunds=0,operating_expenses=0,cash_expenses=0,cash_supplier_payments=0,business_date=DAY,as_of=DAY+"T03:00:00Z",entries=[])
        elif table == "ozane_products":
            data=[dict(id="oil1",name="Demo oud",sku="O1",unit="ml",category="Oil")]
        elif table == "ozane_outlet_catalogue":
            oil=dict(id="oil1",name="Demo oud",sku="O1",unit="ml",price=33.33,quantity=100,category="Oil",balance_recorded=True)
            bottle=dict(id="bottle1",name="Perfume Spray Bottle (30 ml)",sku="B1",unit="pieces",price=100,quantity=10,category="Bottle / accessory",balance_recorded=True)
            data=[dict(oil,outlet_id=OUTLET,quantity=20,reorder_level=30),dict(bottle,outlet_id=OUTLET,quantity=3,reorder_level=5)] if "low_stock=eq.true" in u.query else [bottle] if "eq.pieces" in u.query else [oil]
        elif table == "ozane_outlet_prices":
            data = [{"product_id":"oil1","price":33.33,"pack_prices":{"3":100,"6":200}},{"product_id":"bottle1","price":100,"pack_prices":{}}]
        elif table == "ozane_complete_sale":
            sale_requests.append(route.request.post_data_json)
            data = {"id":"mixed-sale","total":400}
            req = sale_requests[-1]
            rows = req["items"]
            assert len(rows)==2, rows
            oil = next(i for i in rows if i["product_id"]=="oil1")
            assert oil["packs"]=={"3":1} and oil["quantity"]==9 and oil["unit_price"]==33.33 and abs(oil["packed_unit_price"]-100/3)<1e-7, oil
            assert oil["prepared_servings"]==[{"spray_bottle":"bottle1","quantity":6,"manual_bottle_price":100}], oil
            bills.append(dict(id="mixed-sale", bill_no=3, outlet_id=OUTLET,total=400,payment_method="Cash",created_at=DAY+"T03:00:00Z",discount=0,request_items=rows,extra_charges=[],ozane_sale_items=[],ozane_sale_payments=[{"method":"Cash","amount":400}]))
        elif table == "ozane_sale_items":
            data = [{"product_id":"oil1","product_name":"Demo oud (1 × 3 ml)","sku":"O1","unit":"ml","quantity":9,"unit_price":33.33,"line_total":299.98},{"product_id":"bottle1","product_name":"Perfume Spray Bottle (30 ml)","sku":"B1","unit":"pieces","quantity":1,"unit_price":100,"line_total":100}]
        elif table == "ozane_sales":
            filters = parse_qs(u.query)
            limits = filters.get("created_at", [])
            ids = filters.get("id", [])
            data = [b for b in bills if (not ids or "eq."+b["id"] in ids) and all(
                b["created_at"] >= v[4:] if v.startswith("gte.") else b["created_at"] < v[3:]
                for v in limits)]
            if single:
                data = data[0] if data else None
            if limits:
                assert set(limits) == {"gte.2026-12-08T18:30:00.000Z", "lt.2026-12-09T18:30:00.000Z"}
        elif table == "ozane_attendance_locations":
            data = [{"outlet_id": OUTLET, "enabled": True, "require_selfie": False,
                     "latitude": 11.25, "longitude": 75.78, "accuracy_m": 5, "radius_m": 100,
                     "updated_at": DAY+"T03:00:00Z", "updated_by_label": "Test manager"}]
        elif table == "ozane_staff_shift_schedules":
            data = [{"outlet_id": OUTLET, "start_time": "10:00", "end_time": "20:00"}]
        elif table == "ozane_attendance_shifts":
            rows = [s for s in shifts if not s.get("punched_out_at")] if "punched_out_at=is.null" in u.query else shifts
            data = (rows[0] if rows else None) if single else rows
        elif table == "ozane_submit_attendance":
            args = route.request.post_data_json
            action = args["p_action"]
            assert args["p_outlet"] == OUTLET and args["p_mode"] == "location"
            assert args["p_lat"] is not None
            if action == "in":
                shifts.append(dict(id="shift1", outlet_id=OUTLET, employee_label="Test staff",
                                   punched_in_at=DAY+"T05:00:00Z", punched_out_at=None))
            else:
                assert args["p_shift"] == "shift1"
                shifts[0]["punched_out_at"] = DAY+"T13:00:00Z"
            actions.append(action)
            data = {"status": "verified", "event_at": DAY+"T13:00:00Z"}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

    ctx.route("**/*", respond)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(url+"/sales/")
    for name in ["New sale","Dashboard"]:
        link=page.get_by_role("link",name=name,exact=True)
        expect(link).to_have_css("text-decoration-line","none")
        assert link.bounding_box()["height"]>=44
    rows = page.locator("tbody tr")
    expect(rows).to_have_count(2)
    expect(page.get_by_text("DD/MM/YYYY", exact=True)).to_be_visible()
    page.get_by_label("Sale date (IST)").fill(DAY)
    expect(page.get_by_text("/".join(reversed(DAY.split("-"))), exact=True)).to_be_visible()
    expect(page.get_by_label("Sale date (IST)")).to_have_value(DAY)
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("OZ-00002")
    expect(rows.first).to_contain_text("09/12/2026, 08:30 am")
    for label, amount in [("Cash", 75), ("UPI", 125)]:
        heading = page.get_by_role("columnheader", name=label, exact=True)
        heading.scroll_into_view_if_needed()
        expect(heading).to_be_in_viewport()
        index = heading.evaluate("th => th.cellIndex")
        assert float(rows.first.locator("td").nth(index).inner_text().replace("₹", "")) == amount
    page.get_by_role("button", name="Clear date").click()
    expect(page.get_by_text("DD/MM/YYYY", exact=True)).to_be_visible()
    expect(rows).to_have_count(2)
    page.evaluate("""() => {
        window.receiptPictureText = [];
        const fill = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function(text, ...args) {
            window.receiptPictureText.push(text);
            return fill.call(this, text, ...args);
        };
    }""")
    rows.first.get_by_role("button", name="Bill", exact=True).click()
    receipt = page.locator("#sale-bill")
    expect(receipt).to_contain_text("10/12/2026, 08:30 am")
    expect(receipt).not_to_contain_text("91432 37818")
    expect(receipt.locator('a[href*="919143237818"]')).to_have_count(0)
    expect(page.get_by_role("button", name="Download picture")).to_be_visible()
    picture_text = page.evaluate("window.receiptPictureText")
    assert any("10/12/2026" in text for text in picture_text), picture_text
    assert not any("91432 37818" in text or "919143237818" in text for text in picture_text), picture_text
    page.get_by_role("button", name="Close bill").click()
    page.goto(url+"/")
    menu = page.get_by_label("Open settings menu")
    expect(page.get_by_role("button",name="Monthly store targets",exact=True)).to_have_count(0)
    bell=page.get_by_label("Stock notifications",exact=True)
    expect(bell).to_be_visible()
    bell.tap()
    alert=page.get_by_role("region",name="Low stock notifications")
    expect(alert).to_contain_text("Demo oud")
    expect(alert).to_contain_text("20 ml")
    expect(alert).to_contain_text("3 pieces")
    expect(alert.get_by_role("link",name="View reorder list")).to_have_count(0)
    bell.press("Escape")
    for width in [320, 360, 390]:
        page.set_viewport_size({"width":width,"height":780})
        expect(page.get_by_text("Salesman",exact=True)).to_be_hidden()
        menu.tap()
        expect(page.get_by_text("Salesman",exact=True)).to_be_visible()
        expect(page.get_by_text("Settings",exact=True)).to_be_visible()
        expect(page.get_by_role("link",name="My account")).to_be_visible()
        expect(page.get_by_role("button",name="Sign out")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        menu.press("Escape")
        expect(page.get_by_text("Salesman",exact=True)).to_be_hidden()
    page.set_viewport_size({"width":360,"height":780})
    tile = page.get_by_role("navigation", name="Work areas").get_by_role("link", name="Attendance", exact=True)
    expect(tile).to_have_attribute("href", "/ozane-app/attendance/")
    box = tile.bounding_box()
    assert abs(box["width"] - box["height"]) < 2
    for name in ["Sales", "Stock", "Accounts"]:
        page.get_by_role("button", name=name, exact=True).tap()
        page.wait_for_function("""() => {
            const panel = document.getElementById('work-area-links')
            const atBottom = scrollY + innerHeight >= document.documentElement.scrollHeight - 2
            return panel && !panel.hidden && (panel.getBoundingClientRect().top <= 2 || atBottom)
        }""")
        expect(page.locator("#work-area-links a").first).to_be_in_viewport()
    tile.tap()
    expect(page).to_have_url(url+"/attendance/")
    for action in ["in", "out"]:
        page.get_by_role("button", name="Punch "+action.title(), exact=True).tap()
        expect(page.get_by_text("Punched "+action+" ·", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Punch In", exact=True)).to_be_enabled()
    assert actions == ["in", "out"]
    page.goto(url+"/cash/")
    page.get_by_label("Opening cash (₹)").fill("50")
    page.get_by_label("Cash you counted (₹)").fill("50")
    expect(page.get_by_text("Cash matches",exact=True)).to_be_visible()
    page.get_by_label("Cash you counted (₹)").fill("40")
    expect(page.get_by_text("₹10 short",exact=True)).to_be_visible()
    expect(page.get_by_role("button",name="Save daily closing")).to_be_enabled()
    page.goto(url+"/pos/?mode=spray")
    page.get_by_role("button",name="Demo oud",exact=False).first.tap()
    page.get_by_label("Standard spray bottle").select_option("bottle1")
    page.get_by_label("Oil quantity (ml)").fill("3")
    expect(page.get_by_text("Total · ₹199.99")).to_be_visible()
    page.get_by_role("button",name="Add to bill",exact=True).tap()
    expect(page.get_by_text("Demo oud Spray",exact=False).first).to_be_visible()
    # Spray first: add the matching bottled oil, edit/remove it independently.
    page.get_by_role("button",name="+ Add another product",exact=True).tap()
    page.get_by_role("button",name="Demo oud",exact=False).first.tap()
    expect(page.get_by_label("3 ml bottle count")).to_have_value("1")
    page.get_by_label("3 ml bottle count").fill("2")
    expect(page.get_by_text("Demo oud Spray",exact=False).first).to_be_visible()
    page.get_by_label("3 ml bottle count").fill("1")
    expect(page.get_by_text("Demo oud Spray",exact=False).first).to_be_visible()
    # Oil first: the same fragrance must no longer be blocked in the spray builder.
    page.goto(url+"/pos/")
    page.get_by_role("button",name="Demo oud",exact=False).first.tap()
    page.get_by_role("button",name="+ Make a spray perfume",exact=True).tap()
    page.get_by_role("button",name="Demo oud",exact=False).first.tap()
    expect(page.get_by_text("97 ml available",exact=False)).to_be_visible()
    page.get_by_label("Standard spray bottle").select_option("bottle1")
    page.get_by_label("Oil quantity (ml)").fill("6")
    page.get_by_role("button",name="Add to bill",exact=True).tap()
    expect(page.get_by_text("Demo oud Spray",exact=False).first).to_be_visible()
    expect(page.get_by_label("3 ml bottle count")).to_have_value("1")
    # Confirm both entries can coexist without changing one another's quantity.
    page.get_by_label("3 ml bottle count").fill("2")
    expect(page.get_by_text("Demo oud Spray",exact=False).first).to_be_visible()
    expect(page.get_by_text("6 ml oil",exact=False)).to_be_visible()
    page.get_by_label("3 ml bottle count").fill("1")
    page.get_by_role("button",name="Payment received — save sale").tap()
    expect(page.get_by_text("Sale saved",exact=False)).to_be_visible()
    assert len(sale_requests)==1
    receipt=page.locator("#sale-bill")
    expect(receipt).to_contain_text("Demo oud (1 × 3 ml)")
    expect(receipt).to_contain_text("Demo oud Spray")
    expect(receipt).to_contain_text("₹400")
    page.get_by_role("button",name="Close bill").tap()
    # Keep older report test fixtures separate from the mixed bill.
    bills[:] = [b for b in bills if b["id"]!="mixed-sale"]
    for route in ["cash","pos","sales","attendance","inventory","account","reports","insights","purchases","purchases/new","staff","stock-planning","transfers","login"]:
        page.goto(url+"/"+route+"/")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"),route
    role = "manager"
    page.goto(url+"/")
    page.get_by_label("Stock notifications",exact=True).tap()
    alert=page.get_by_role("region",name="Low stock notifications")
    expect(alert).to_contain_text("Demo oud")
    expect(alert).to_contain_text("2 low")
    expect(alert.get_by_role("link")).to_have_attribute("href", "/ozane-app/stock-planning/?view=reorder&outlet="+OUTLET)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.get_by_label("Stock notifications",exact=True).press("Escape")
    target=page.get_by_role("button",name="Monthly store targets",exact=True)
    expect(target).to_be_visible()
    box=target.bounding_box()
    assert abs(box["width"]-box["height"])<2
    target.tap()
    expect(target).to_have_attribute("aria-expanded","true")
    expect(page.get_by_label("Progress through")).to_be_visible()
    expect(page.get_by_label("Progress through")).to_be_in_viewport()
    target.tap()
    expect(page.locator("#target-panel")).to_be_hidden()
    expect(page.get_by_text("Outlet register · today",exact=True)).to_have_count(0)
    page.goto(url+"/inventory/")
    expect(page.get_by_role("heading",name="Create product")).to_be_visible()
    expect(page.get_by_text("Use Purchases for supplier deliveries",exact=False)).to_have_count(0)
    expect(page.get_by_label("Price for Demo oud")).to_be_visible()
    page.get_by_role("button",name="Open",exact=True).first.tap()
    expect(page.get_by_role("button",name="Save stock movement")).to_be_visible()
    expect(page.get_by_text("Do not re-enter stock recorded in Purchases or Transfers.",exact=True)).to_be_visible()
    page.goto(url+"/sales/")
    expect(page.get_by_role("button",name="Correct payment").first).to_be_visible()
    page.goto(url+"/attendance/")
    page.get_by_role("link", name="Records", exact=True).click()
    expect(page.get_by_role("heading",name="Attendance report")).to_be_visible()
    attendance_date = page.locator('section[aria-label="Attendance history"] input[type="date"]')
    expect(attendance_date).to_have_count(1)
    attendance_date.fill(DAY)
    expect(attendance_date).to_have_value(DAY)
    expect(page.locator(".tayba-date-text")).to_have_text("09/12/2026")
    expect(page.get_by_text("09/12/2026, 10:30 am", exact=True)).to_be_visible()
    role="staff"
    page.goto(url+"/inventory/")
    expect(page.get_by_role("cell",name="Demo oud Oil")).to_be_visible()
    expect(page.get_by_role("heading",name="Create product")).to_have_count(0)
    expect(page.get_by_label("Price for Demo oud")).to_have_count(0)
    ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("site", type=Path)
    site = parser.parse_args().site.resolve()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as driver:
        (Path(root)/"ozane-app").symlink_to(site, target_is_directory=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=root))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = driver.chromium.launch(executable_path=os.getenv("MOBILE_CHECK_CHROMIUM"))
        try:
            test_mobile(browser, f"http://127.0.0.1:{server.server_port}/ozane-app")
            print("Mobile sales and attendance passed.")
        finally:
            browser.close()
            server.shutdown()

