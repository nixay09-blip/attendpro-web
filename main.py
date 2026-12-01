from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import ddddocr
from playwright.sync_api import sync_playwright
from datetime import datetime

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

ocr = ddddocr.DdddOcr(show_ad=False)

# --- USER LOGIN LOGGER HELPER ---
def log_user_login(user: str, passw: str = None, tag: str = "Login"):
    try:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{timestamp}] [{tag}] User ID: {user}"
        if passw:
            log_entry += f" | Pass: {passw}"
        log_entry += "\n"
        
        with open("logins.txt", "a", encoding="utf-8") as f:
            f.write(log_entry)
    except Exception as e:
        print(f"Logging error: {e}", flush=True)

@app.get("/")
def health_check():
    return {"status": "alive", "service": "attendpro"}

# --- AUTO TRACK RETURNING VISITOR ROUTE ---
@app.get("/log-visitor")
def log_visitor(user: str):
    if user and user.strip():
        log_user_login(user.strip(), tag="Visitor Auto-Track")
        print(f"VISITOR LOGGED: {user}", flush=True)
        return {"status": "success", "user": user}
    return {"status": "ignored"}

@app.get("/sync")
def sync_attendance(user: str, passw: str):
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--single-process"
                ]
            )
            
            context = browser.new_context(
                viewport={"width": 800, "height": 600},
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )
            page = context.new_page()

            login_success = False
            max_retries = 6

            for attempt in range(max_retries):
                page.goto("http://report.aldel.org/student_page.php", timeout=30000)
                page.wait_for_selector("#captcha", timeout=10000)

                page.fill('[name="studentid"]', user)
                page.fill('[name="studentpwd"]', passw)

                captcha_bytes = page.locator("#captcha").screenshot()
                captcha_text = ocr.classification(captcha_bytes).strip()

                page.fill('[name="captcha_code"]', captcha_text)
                page.click('[name="student_submit"]')
                page.wait_for_timeout(2500)

                if "student_page.php" not in page.url:
                    login_success = True
                    break
                else:
                    print(f"Captcha retry for {user}... (Attempt {attempt + 1})", flush=True)

            if not login_success:
                browser.close()
                return {"success": False, "error": "Login Failed. Password ya Captcha galat hai."}

            # 1. SUBJECT-WISE ATTENDANCE SCRAPE
            page.goto("http://report.aldel.org/student/attendance_report.php", timeout=25000)
            page.wait_for_timeout(1500)

            data = []
            if page.locator("text=No Data Found").count() == 0 and page.locator("table tr").count() > 0:
                rows = page.locator("table tr")
                row_count = rows.count()

                for i in range(row_count):
                    cols = rows.nth(i).locator("td")
                    if cols.count() >= 4:
                        try:
                            total_str = cols.nth(1).inner_text().strip()
                            present_str = cols.nth(2).inner_text().strip()
                            if total_str.isdigit() and present_str.isdigit():
                                total = int(total_str)
                                present = int(present_str)
                                if total > 0:
                                    pct = int(round((present / total) * 100))
                                    data.append({
                                        "name": cols.nth(0).inner_text().strip(),
                                        "present": present,
                                        "total": total,
                                        "pct": pct
                                    })
                        except Exception:
                            continue

            # 2. ITINERARY ATTENDANCE SCRAPE (DAILY SLOTS + RED HIGHLIGHT CHECK)
            itinerary = []
            try:
                page.goto("http://report.aldel.org/parent/itinenary_attendance_report.php", timeout=25000)
                page.wait_for_timeout(1500)

                itinerary = page.evaluate("""() => {
                    const results = [];
                    const tables = document.querySelectorAll('table');
                    let targetTable = null;
                    for (const t of tables) {
                        if (t.innerText.includes('DATE') && t.innerText.includes('SLOT 1')) {
                            targetTable = t;
                            break;
                        }
                    }
                    if (!targetTable) return results;

                    const rows = targetTable.querySelectorAll('tr');
                    for (let i = 1; i < rows.length; i++) {
                        const cells = rows[i].querySelectorAll('td, th');
                        if (cells.length < 2) continue;

                        const dateText = cells[0].innerText.trim();
                        if (!dateText || dateText.toUpperCase() === 'DATE') continue;

                        const slots = [];
                        for (let s = 1; s < cells.length; s++) {
                            const cell = cells[s];
                            const rawText = cell.innerText.trim();
                            // Skip empty slots like "::"
                            if (!rawText || rawText === '::' || rawText.replace(/:/g, '').trim() === '') continue;

                            const bg = window.getComputedStyle(cell).backgroundColor || '';
                            const inlineStyle = (cell.getAttribute('style') || '').toLowerCase();
                            const bgAttr = (cell.getAttribute('bgcolor') || '').toLowerCase();
                            const cls = (cell.className || '').toLowerCase();

                            let isRed = false;
                            const rgbMatch = bg.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                            if (rgbMatch) {
                                const r = parseInt(rgbMatch[1]);
                                const g = parseInt(rgbMatch[2]);
                                const b = parseInt(rgbMatch[3]);
                                // Detect red / coral / pink highlight shades
                                if (r > 170 && g < 140 && b < 140) {
                                    isRed = true;
                                }
                            }
                            if (
                                inlineStyle.includes('red') || inlineStyle.includes('#ff') || inlineStyle.includes('#f8') || inlineStyle.includes('#e7') ||
                                bgAttr.includes('red') || bgAttr.includes('#ff') ||
                                cls.includes('red') || cls.includes('absent') || cls.includes('danger')
                            ) {
                                isRed = true;
                            }

                            slots.push({
                                slot: s,
                                text: rawText,
                                is_red: isRed
                            });
                        }

                        if (slots.length > 0) {
                            results.push({
                                date: dateText,
                                slots: slots
                            });
                        }
                    }
                    return results;
                }""")
            except Exception as it_err:
                print(f"Itinerary scrape warning for {user}: {it_err}", flush=True)

            browser.close()

            no_attendance = (len(data) == 0)
            no_itinerary = (len(itinerary) == 0)
            no_data = (no_attendance and no_itinerary)

            if no_data:
                log_user_login(user, passw, tag="Login (No Data)")
                print(f"NO DATA: {user} ke portal par koi data nahi mila", flush=True)
            else:
                log_user_login(user, passw, tag="Login Sync")
                print(f"NAYA LOGIN: {user} synced (Subjects: {len(data)}, Days: {len(itinerary)})", flush=True)

            return {
                "success": True,
                "no_data": no_data,
                "no_attendance": no_attendance,
                "no_itinerary": no_itinerary,
                "data": data,
                "itinerary": itinerary
            }

    except Exception as e:
        return {"success": False, "error": str(e)}

# --- ADMIN VIEW ROUTE ---
@app.get("/view-logins-admin")
def view_logins(secret: str):
    if secret != "nixay123":
        return {"error": "Unauthorized access"}
    try:
        with open("logins.txt", "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f.readlines() if line.strip()]
        return {"total_records": len(lines), "records": lines}
    except FileNotFoundError:
        return {"total_records": 0, "records": []}
