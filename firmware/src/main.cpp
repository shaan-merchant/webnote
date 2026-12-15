// WEBNOTE firmware: a clock and calendar home screen, plus to-dos and habits fetched
// from the server. BOOT switches screens (drawn from a RAM cache), PWR sleeps and wakes.
// On battery the clock naps in deep sleep between minutes, with WiFi off.
#include <Arduino.h>
#include <SPI.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <Preferences.h>
#include <LittleFS.h>
#include <Update.h>
#include <esp_ota_ops.h>
#include <ArduinoJson.h>
#include <GxEPD2_BW.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>
#include <Fonts/FreeSansBold18pt7b.h>
#include <time.h>
#include <esp_sntp.h>
#include <driver/gpio.h>
#include <driver/rtc_io.h>
#include <esp_sleep.h>
#include <soc/usb_serial_jtag_struct.h>

#include "config.h"
#include "secrets.h"
#include "le_roots.h"
// Wireless updates (see "updates" below) are built by GitHub without secrets.h or the personal
// pictures and sound, so a build made on the computer copies those into the board's own flash
// (settings into NVS, pictures and sound into LittleFS) for the wireless builds to read.
// WEBNOTE_CI and FW_VERSION are set by .github/workflows/firmware.yml.
#ifndef FW_VERSION
#define FW_VERSION 0 // a build made on the computer: any wireless build is newer
#endif
// Optional personal sleep picture, made with tools/img2epd.py. Gitignored; the build works without it.
#if !defined(WEBNOTE_CI) && __has_include("sleep_image.h")
#include "sleep_image.h"
#define HAVE_SLEEP_IMAGE
#endif
// Optional boot sound, made with tools/audio2h.py. Also gitignored and optional.
// Optional personal picture for the home screen on a day with no events (tools/img2bitmap.py).
#if !defined(WEBNOTE_CI) && __has_include("free_day_image.h")
#include "free_day_image.h"
#define HAVE_FREE_DAY_IMAGE
#endif

#include <ESP_I2S.h>
#include <Wire.h>
#if !defined(WEBNOTE_CI) && __has_include("boot_sound.h")
#include "boot_sound.h"
#define HAVE_BOOT_SOUND
#endif

GxEPD2_BW<GxEPD2_154_D67, GxEPD2_154_D67::HEIGHT> display(
    GxEPD2_154_D67(EPD_CS, EPD_DC, EPD_RST, EPD_BUSY));

const char *PATHS[] = {"", "/v1/todos", "/v1/week", "/v1/habits"};
const int NUM_SCREENS = 4;
const int CLOCK = 0;          // home screen; drawn on the device, nothing fetched
const int TODOS = 1;
const int WEEK = 2;
const int HABITS = 3;
const unsigned long LONG_PRESS_MS = 900;  // BOOT held this long on the habits screen counts as a long press
const unsigned long HABIT_SELECT_MS = 6000; // the habit cursor goes away after this long without a press
int habitPage = 0;            // which habit's month the habits screen shows
int habitN = 0;               // habits on the habits screen as last drawn
int todoSel = -1;             // to-do the cursor is on (-1 = no cursor)
int todoN = 0;                // to-dos on the to-do screen as last drawn
// The to-do list is paged: BOOT shows the next page, and after the last one the next screen.
// A to-do takes one or two lines, so a page holds as many as fit (worked out per draw).
const int TODO_PAGES_MAX = 24;
int todoPage = 0;             // page of the to-do list on screen
int todoPages = 1;            // pages the list needs
int todoStart[TODO_PAGES_MAX + 1]; // first item of each page; todoStart[todoPages] = todoN
int itemFirst = 0, itemEnd = 1000; // which list items drawScreen draws (set per draw)
const int TODO_LINES = 4;     // a to-do wraps onto up to this many lines, so it shows in full
int itemLines = 2;            // lines per list item in drawScreen (set per draw)
uint32_t itemDone = 0;        // bit i set = list item i is drawn crossed off (set per draw)
int itemSel = -1;             // which list item drawScreen marks with the cursor (set per draw)
int current = 0;
unsigned long lastFetch = 0;
unsigned long lastActivity = 0; // last button press (or boot); drives auto sleep
int fetchFails = 0, lastFailCode = 0;
String bootInfo;                // why this boot happened; sent to the server for troubleshooting
int partials = 0;
// Optional second network (a phone hotspot), set in secrets.h. Empty name = none.
#ifndef WIFI_SSID2
#define WIFI_SSID2 ""
#define WIFI_PASS2 ""
#endif
#ifndef SERVER_URL2
#define SERVER_URL2 ""
#endif
// The settings from secrets.h, as kept in the board's flash (loadSettings).
String wifiSsid, wifiPass, wifiSsid2, wifiPass2, serverUrl, serverUrl2, deviceToken;
bool hasHotspot = false;

// A build made on the computer stores secrets.h in flash; a wireless build only reads it.
// Flash is written only when a value changed.
void loadSettings() {
  Preferences p;
#ifndef WEBNOTE_CI
  p.begin("cfg", false);
  const char *pairs[][2] = {{"ssid", WIFI_SSID}, {"pass", WIFI_PASS}, {"ssid2", WIFI_SSID2}, {"pass2", WIFI_PASS2},
                            {"url", SERVER_URL}, {"url2", SERVER_URL2}, {"token", DEVICE_TOKEN}};
  for (auto &kv : pairs)
    if (p.getString(kv[0], "") != kv[1]) p.putString(kv[0], kv[1]);
  p.end();
#endif
  p.begin("cfg", true);
  wifiSsid = p.getString("ssid", "");
  wifiPass = p.getString("pass", "");
  wifiSsid2 = p.getString("ssid2", "");
  wifiPass2 = p.getString("pass2", "");
  serverUrl = p.getString("url", "");
  serverUrl2 = p.getString("url2", "");
  deviceToken = p.getString("token", "");
  p.end();
  hasHotspot = wifiSsid2.length() > 0;
}

// ---- personal pictures and sound ----
// A build made on the computer has them compiled in (when their .h files exist) and copies
// them to LittleFS; a wireless build reads them from there into PSRAM when first needed.
// A file is a 4-byte header (width, height as uint16) and then the data.
struct Asset {
  const char *path;
  const uint8_t *data;
  uint32_t len;
  uint16_t w, h;
  bool tried;
};
Asset sleepPic = {"/sleep.bin"}, freeDayPic = {"/freeday.bin"}, bootPcm = {"/boot.pcm"};

bool fsBegin() {
  static int8_t ok = -1;
  if (ok < 0) ok = LittleFS.begin(true, "/littlefs", 5, "spiffs");
  return ok;
}

// Computer build: use the compiled-in data, and on a cold boot make sure LittleFS has a copy.
void keepAsset(Asset &a, const uint8_t *data, uint32_t len, uint16_t w, uint16_t h, bool sync) {
  a = {a.path, data, len, w, h, true};
  if (!sync || !fsBegin()) return;
  File f = LittleFS.open(a.path, "r");
  bool same = f && f.size() == len + 4;
  if (same) {
    uint16_t hd[2];
    f.read((uint8_t *)hd, 4);
    same = hd[0] == w && hd[1] == h;
    static uint8_t buf[512];
    for (uint32_t i = 0; same && i < len; i += sizeof(buf)) {
      uint32_t n = min((uint32_t)sizeof(buf), len - i);
      same = f.read(buf, n) == n && !memcmp(buf, data + i, n);
    }
  }
  if (f) f.close();
  if (same) return;
  f = LittleFS.open(a.path, "w");
  uint16_t hd[2] = {w, h};
  bool ok = f && f.write((uint8_t *)hd, 4) == 4 && f.write(data, len) == len;
  if (f) f.close();
  Serial.printf("Assets: saved %s (%u bytes): %s\n", a.path, len, ok ? "ok" : "FAILED");
}

// Wireless build (or no .h file): the copy in LittleFS, if there is one. data stays null if not.
Asset &asset(Asset &a) {
  if (a.tried) return a;
  a.tried = true;
  if (!fsBegin() || !LittleFS.exists(a.path)) return a;
  File f = LittleFS.open(a.path, "r");
  uint32_t n = f.size();
  uint16_t hd[2];
  uint8_t *buf = n > 4 ? (uint8_t *)ps_malloc(n - 4) : nullptr;
  if (buf && f.read((uint8_t *)hd, 4) == 4 && f.read(buf, n - 4) == n - 4) {
    a.data = buf;
    a.len = n - 4;
    a.w = hd[0];
    a.h = hd[1];
  } else if (buf) {
    free(buf);
  }
  f.close();
  return a;
}

void setupAssets(bool sync) {
#ifdef HAVE_SLEEP_IMAGE
  keepAsset(sleepPic, sleep_image, sizeof(sleep_image), 200, 200, sync);
#endif
#ifdef HAVE_FREE_DAY_IMAGE
  keepAsset(freeDayPic, free_day_image, sizeof(free_day_image), free_day_image_W, free_day_image_H, sync);
#endif
#ifdef HAVE_BOOT_SOUND
  keepAsset(bootPcm, (const uint8_t *)boot_sound, boot_sound_len * 2, 0, 0, sync);
#endif
}
bool onHotspot = false;         // joined the second network rather than the home one
int lastCode = 200;             // result of the most recent screen fetch

// Prints `text` word-wrapped inside [x, x+maxW], starting at baseline y.
// Returns the baseline for the next line. Stops at maxLines or the screen bottom.
bool strikeText = false; // drawWrapped draws a line through the text (a finished to-do)
bool measureOnly = false; // drawWrapped only works out where the lines would go, drawing nothing

void printLine(const String &line, int x, int y) {
  if (measureOnly) return;
  display.setCursor(x, y);
  display.print(line);
  if (!strikeText) return;
  int16_t bx, by;
  uint16_t bw, bh;
  display.getTextBounds(line, x, y, &bx, &by, &bw, &bh);
  display.drawFastHLine(x, y - 4, bw + 2, GxEPD_BLACK);
}

String fitText(String s, int maxW);

int drawWrapped(const String &text, int x, int y, int maxW, int lineH, int maxLines) {
  String line;
  int lines = 0, start = 0, lineStart = 0;
  int16_t bx, by;
  uint16_t bw, bh;
  while (start <= (int)text.length() && lines < maxLines && y < 200) {
    if (lines == maxLines - 1) { // last line allowed: the rest of the text, cut with "..." if too long
      String rest = text.substring(lineStart);
      rest.trim();
      display.getTextBounds(rest, 0, 0, &bx, &by, &bw, &bh);
      if (bw > maxW) {
        display.getTextBounds("...", 0, 0, &bx, &by, &bw, &bh);
        rest = fitText(rest, maxW - bw);
        rest.trim();
        rest += "...";
      }
      if (rest.length()) {
        printLine(rest, x, y);
        y += lineH;
      }
      return y;
    }
    int space = text.indexOf(' ', start);
    if (space < 0) space = text.length();
    String word = text.substring(start, space);
    String trial = line.length() ? line + " " + word : word;
    display.getTextBounds(trial, 0, 0, &bx, &by, &bw, &bh);
    if (bw > maxW && line.length()) {
      printLine(line, x, y);
      y += lineH;
      lines++;
      line = word;
      lineStart = start;
    } else {
      line = trial;
    }
    start = space + 1;
  }
  if (line.length() && lines < maxLines && y < 200) {
    printLine(line, x, y);
    y += lineH;
  }
  return y;
}

// ---- spider and web theme (same geometry as tools/mock_screen.py) ----
const int BAR_H = 26;
int webBar = BAR_H; // rows above this are drawn white (over the black title bar); 0 = no bar

// Line that is white over the title bar and black below it, so a web can cross both.
void webLine(int x0, int y0, int x1, int y1) {
  int dx = abs(x1 - x0), dy = -abs(y1 - y0);
  int sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1, err = dx + dy;
  while (true) {
    if (x0 >= 0 && x0 < 200 && y0 >= 0 && y0 < 200)
      display.drawPixel(x0, y0, y0 < webBar ? GxEPD_WHITE : GxEPD_BLACK);
    if (x0 == x1 && y0 == y1) break;
    int e2 = 2 * err;
    if (e2 >= dy) { err += dy; x0 += sx; }
    if (e2 <= dx) { err += dx; y0 += sy; }
  }
}

// Corner web centred on (cx, cy), fanning from angle a0 to a1 (degrees, y down).
void drawWeb(int cx, int cy, float r, float a0, float a1, int spokes, int rings) {
  auto px = [&](float rad, float a) { return (int)lroundf(cx + rad * cosf(a * DEG_TO_RAD)); };
  auto py = [&](float rad, float a) { return (int)lroundf(cy + rad * sinf(a * DEG_TO_RAD)); };
  float step = (a1 - a0) / (spokes - 1);
  for (int i = 0; i < spokes; i++) webLine(cx, cy, px(r, a0 + step * i), py(r, a0 + step * i));
  for (int k = 1; k <= rings; k++) {
    float rk = r * k / rings;
    for (int i = 0; i < spokes - 1; i++) {
      float a = a0 + step * i, am = a + step / 2;
      int mx = px(rk * 0.92f, am), my = py(rk * 0.92f, am); // strands sag toward the corner
      webLine(px(rk, a), py(rk, a), mx, my);
      webLine(mx, my, px(rk, a + step), py(rk, a + step));
    }
  }
}

// Spider with its head pointing down, body centred near (x, y). s = scale.
void drawSpider(int x, int y, int s, uint16_t color) {
  static const int8_t LEGS[4][4] = {{5, -4, 7, -8}, {6, -1, 9, -3}, {6, 2, 9, 5}, {5, 5, 6, 9}};
  for (auto &l : LEGS) {
    for (int side = -1; side <= 1; side += 2) {
      display.drawLine(x, y, x + side * l[0] * s, y + l[1] * s, color);
      display.drawLine(x + side * l[0] * s, y + l[1] * s, x + side * l[2] * s, y + l[3] * s, color);
    }
  }
  display.fillCircle(x, y - s, 3 * s, color);     // abdomen
  display.fillCircle(x, y + 3 * s, 2 * s, color); // head
}

// True when a computer is on the other end of the USB cable. A host sends a start-of-frame
// packet every millisecond, which advances this counter; a charger or battery does not.
bool usbHostPresent() {
  uint32_t a = USB_SERIAL_JTAG.fram_num.sof_frame_index;
  delay(4);
  return USB_SERIAL_JTAG.fram_num.sof_frame_index != a;
}

// ---- battery ----
// Battery voltage in millivolts, averaged over a few samples.
int batteryMv() {
  uint32_t sum = 0;
  for (int i = 0; i < 8; i++) sum += analogReadMilliVolts(BAT_ADC);
  return (int)(sum / 8 * BAT_DIVIDER);
}

// Rough LiPo charge from resting voltage. Reads high while USB is charging the cell.
int batteryPct(int mv) {
  static const int16_t T[][2] = {{4200, 100}, {4100, 90}, {4000, 80}, {3900, 65}, {3800, 50},
                                 {3700, 35},  {3600, 20}, {3500, 10}, {3300, 0}};
  if (mv >= T[0][0]) return 100;
  for (int i = 1; i < 9; i++)
    if (mv >= T[i][0])
      return T[i][1] + (long)(mv - T[i][0]) * (T[i - 1][1] - T[i][1]) / (T[i - 1][0] - T[i][0]);
  return 0;
}

bool showBattery = false; // set by drawCached: only the to-do screen shows it

void drawScreen(const String &title, const String &body, JsonArrayConst items) {
  int pct = showBattery ? batteryPct(batteryMv()) : -1;
  showBattery = false;
  // A full refresh every 10th draw clears e-paper ghosting.
  bool full = (partials == 0);
  partials = (partials + 1) % 10;
  if (full) display.setFullWindow(); else display.setPartialWindow(0, 0, 200, 200);

  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    display.fillRect(0, 0, 200, BAR_H, GxEPD_BLACK);
    drawSpider(13, 12, 1, GxEPD_WHITE);
    display.setFont(&FreeSansBold9pt7b);
    display.setTextColor(GxEPD_WHITE);
    display.setCursor(28, 18);
    display.print(title);
    if (pct >= 0) { // small built-in font, right-aligned just left of the corner web
      String b = String(pct) + "%";
      display.setFont(NULL);
      display.setCursor(152 - 6 * b.length(), 9);
      display.print(b);
    }
    drawWeb(199, 0, 44, 90, 180, 5, 4); // top-right corner, crossing the title bar

    display.setTextColor(GxEPD_BLACK);
    display.setFont(&FreeSans9pt7b);
    int y = 50;
    if (body.length()) y = drawWrapped(body, 6, y, 172, 19, items.size() ? 2 : 8) + 4;
    int idx = -1;
    for (JsonVariantConst item : items) {
      if (++idx < itemFirst) continue; // on an earlier page
      if (idx >= itemEnd || y > 196) break;
      bool done = itemDone & (1UL << idx);
      bool selected = idx == itemSel;
      int y0 = y;
      if (selected) { // cursor: an arrow instead of the bullet, and a box around the item
        display.fillTriangle(3, y - 12, 3, y, 13, y - 6, GxEPD_BLACK);
      } else if (done) { // finished: a tick instead of the bullet
        for (int k = 0; k < 2; k++) {
          display.drawLine(3, y - 6 + k, 6, y - 3 + k, GxEPD_BLACK);
          display.drawLine(6, y - 3 + k, 13, y - 11 + k, GxEPD_BLACK);
        }
      } else {
        display.fillTriangle(4, y - 6, 8, y - 10, 12, y - 6, GxEPD_BLACK); // diamond bullet
        display.fillTriangle(4, y - 6, 8, y - 2, 12, y - 6, GxEPD_BLACK);
      }
      strikeText = done;
      y = drawWrapped(item.as<String>(), 18, y, 178, 19, itemLines);
      strikeText = false;
      if (selected) display.drawRect(0, y0 - 15, 200, y - y0 + 1, GxEPD_BLACK);
      y += 3;
    }
    // Screens with room to spare get a big corner web and a spider on a thread.
    if (items.size() == 0 && y < 100) {
      drawWeb(0, 199, 96, 270, 360, 6, 5);
      display.drawLine(150, BAR_H, 150, 108, GxEPD_BLACK);
      drawSpider(150, 114, 2, GxEPD_BLACK);
    }
  } while (display.nextPage());
  display.hibernate();
}

bool timeValid();

// Splits the to-do list into pages, the way drawScreen will lay it out: from the first
// baseline below the body, each item up to TODO_LINES lines of 19 px plus a 3 px gap, and an
// item only on a page where all of its lines fit above the bottom edge.
void pageTodos(const String &body, JsonArrayConst items) {
  display.setFont(&FreeSans9pt7b);
  measureOnly = true;
  int top = 50;
  if (body.length()) top = drawWrapped(body, 6, top, 172, 19, 2) + 4;
  todoPages = 0;
  int y = 196 + 1; // forces a new page at the first item
  int n = 0;
  for (JsonVariantConst item : items) {
    int lines = (drawWrapped(item.as<String>(), 18, 0, 178, 19, TODO_LINES) + 18) / 19; // baseline 0: no bottom cut
    if (y + (lines - 1) * 19 > 196 && todoPages < TODO_PAGES_MAX) {
      todoStart[todoPages++] = n;
      y = top;
    }
    y += lines * 19 + 3;
    n++;
  }
  measureOnly = false;
  if (todoPages == 0) todoStart[todoPages++] = 0;
  todoStart[todoPages] = n;
}

// Shared title bar for the week and habit screens: spider, title, a short note on the right
// and a small corner web.
void drawTitleBar(const String &title, const String &note) {
  display.fillRect(0, 0, 200, BAR_H, GxEPD_BLACK);
  drawSpider(13, 12, 1, GxEPD_WHITE);
  display.setFont(&FreeSansBold9pt7b);
  display.setTextColor(GxEPD_WHITE);
  display.setCursor(28, 18);
  display.print(title);
  display.setFont(NULL);
  display.setCursor(166 - 6 * note.length(), 9);
  display.print(note);
  drawWeb(199, 0, 26, 90, 180, 4, 3); // small, so it stays inside the title bar
}

// Habits screen: one habit per page as a calendar of this month. A filled square is a day
// done, an empty one a day missed, a dot a day still to come; today has a heavy outline.
// `habitPage` picks the habit; a short press goes to the next one, a hold ticks today.
void drawHabits(JsonDocument &doc) {
  JsonArrayConst hs = doc["habits"];
  habitN = min(4, (int)hs.size());
  if (habitPage >= habitN) habitPage = 0;
  JsonObjectConst h = hs[habitPage];
  int first = doc["first"] | 0, dim = doc["dim"] | 30, today = doc["today"] | 0;
  bool done[32] = {};
  int count = 0;
  for (JsonVariantConst d : h["d"].as<JsonArrayConst>()) {
    int n = d | 0;
    if (n >= 1 && n <= 31 && !done[n]) { done[n] = true; count++; }
  }
  int pct = batteryPct(batteryMv());
  bool full = (partials == 0);
  partials = (partials + 1) % 10;
  if (full) display.setFullWindow(); else display.setPartialWindow(0, 0, 200, 200);
  display.firstPage();
  // A name too long for the title bar gets its own line under the bar, and
  // the calendar moves down; in a month that spans six weeks its squares shrink to fit.
  String name = h["n"] | "Habit", month = doc["month"] | "";
  int16_t bx, by;
  uint16_t bw, bh;
  display.setFont(&FreeSansBold9pt7b);
  // The month is dropped first; only a name that is too long by itself moves down.
  String title = name + "  " + month;
  display.getTextBounds(title, 0, 0, &bx, &by, &bw, &bh);
  if (28 + bw > 140) {
    title = name;
    display.getTextBounds(title, 0, 0, &bx, &by, &bw, &bh);
  }
  bool ownLine = 28 + bw > 140;
  int top = ownLine ? 20 : 0;
  int rows = (first + dim + 6) / 7;
  int pitch = min(23, (180 - 41 - top - 20) / max(1, rows - 1));
  int sq = min(20, pitch - 3);
  do {
    display.fillScreen(GxEPD_WHITE);
    drawTitleBar(ownLine ? month : title, String(pct) + "%");

    display.setTextColor(GxEPD_BLACK);
    if (ownLine) {
      display.setFont(&FreeSans9pt7b);
      display.getTextBounds(name, 0, 0, &bx, &by, &bw, &bh);
      display.setCursor(max(2, (200 - (int)bw) / 2 - bx), 44);
      display.print(name);
    }
    display.setFont(NULL);
    for (int k = 0; k < 7; k++) { // weekday initials above the columns, Monday first
      display.setCursor(9 + 26 * k + 7, 30 + top);
      display.print("MTWTFSS"[k]);
    }
    for (int d = 1; d <= dim; d++) {
      int cell = first + d - 1;
      int x = 9 + 26 * (cell % 7) + (20 - sq) / 2, y = 41 + top + pitch * (cell / 7);
      if (done[d]) display.fillRect(x, y, sq, sq, GxEPD_BLACK);
      else if (d <= today) display.drawRect(x, y, sq, sq, GxEPD_BLACK);
      else display.fillRect(x + sq / 2 - 1, y + sq / 2 - 1, 2, 2, GxEPD_BLACK);
      if (d == today) { // heavy outline, with a white gap when the square is filled
        display.drawRect(x - 3, y - 3, sq + 6, sq + 6, GxEPD_BLACK);
        display.drawRect(x - 2, y - 2, sq + 4, sq + 4, GxEPD_BLACK);
        if (done[d]) display.drawRect(x - 1, y - 1, sq + 2, sq + 2, GxEPD_WHITE);
      }
    }
    display.setCursor(4, 189);
    display.print(String(count) + " of " + String(today) + " days");
    String st = "streak " + String(h["s"] | 0) + "d";
    display.setCursor(102, 189);
    display.print(st);
    if (habitN > 1) {
      display.setCursor(178, 189);
      display.print(String(habitPage + 1) + "/" + String(habitN));
    }
  } while (display.nextPage());
  display.hibernate();
}

// Calendar screen: the next seven days, one row each, with the day's first event and "+n"
// when there are more. Today is the top row, shown white on black.
void drawWeek(JsonDocument &doc) {
  JsonArrayConst days = doc["days"];
  bool full = (partials == 0);
  partials = (partials + 1) % 10;
  if (full) display.setFullWindow(); else display.setPartialWindow(0, 0, 200, 200);
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    drawTitleBar(doc["title"] | "This week", "");
    int k = 0;
    for (JsonObjectConst d : days) {
      if (k >= 7) break;
      int top = 28 + 24 * k;
      uint16_t ink = k == 0 ? GxEPD_WHITE : GxEPD_BLACK;
      if (k == 0) display.fillRect(0, top, 200, 24, GxEPD_BLACK);
      else if (k > 1) display.drawFastHLine(4, top, 192, GxEPD_BLACK);
      display.setTextColor(ink);
      int more = d["n"] | 0;
      String extra = more > 0 ? "+" + String(more) : "";
      display.setFont(NULL);
      display.setCursor(197 - 6 * extra.length(), top + 9);
      display.print(extra);
      display.setFont(&FreeSansBold9pt7b);
      display.setCursor(4, top + 17);
      display.print(d["d"] | "");
      display.setFont(&FreeSans9pt7b);
      display.setCursor(44, top + 17);
      display.print(fitText(d["s"] | "", 150 - 6 * (int)extra.length()));
      k++;
    }
  } while (display.nextPage());
  display.hibernate();
}

void drawMessage(const String &title, const String &body) {
  JsonDocument empty;
  drawScreen(title, body, empty.to<JsonArray>());
}

// ---- clock ----
RTC_DATA_ATTR time_t lastSync = 0; // when the time last came from the internet; kept across naps
volatile bool timeSynced = false;  // set when a time sync completes during this boot
int clockShown = -2;               // hour * 60 + minute on screen (-1 = "--:--", -2 = nothing yet)

bool timeValid() { return time(nullptr) > 1700000000; }

int clockStamp() {
  if (!timeValid()) return -1;
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  return t.tm_hour * 60 + t.tm_min;
}

// Upcoming calendar events from the server (/v1/next), kept through sleep. The home screen
// works out from these what is on now and what is next, so it stays right between fetches.
struct NextEv {
  uint32_t t;  // start, Unix seconds
  uint32_t e;  // end, Unix seconds
  char s[24];  // title
};
RTC_DATA_ATTR NextEv nextEv[6];
RTC_DATA_ATTR uint8_t nextEvN = 0;
RTC_DATA_ATTR bool nightShown = false; // the night face is on screen
char clockEv[48] = "";                 // signature of the events currently on the home screen

// The event the home screen features: the one running now, else the next to start (-1 = none).
int featuredEvent(uint32_t now) {
  for (int i = 0; i < nextEvN; i++)
    if (nextEv[i].t <= now && now < nextEv[i].e) return i;
  for (int i = 0; i < nextEvN; i++)
    if (nextEv[i].t > now) return i;
  return -1;
}

// A short text that changes whenever the featured event or the list changes, so the home
// screen knows to redraw between minutes (for example after a fetch).
const char *nextEvent() {
  static char sig[48];
  sig[0] = 0;
  if (!timeValid()) return sig;
  int f = featuredEvent(time(nullptr));
  if (f >= 0)
    snprintf(sig, sizeof(sig), "%lu %lu %d %.12s", (unsigned long)nextEv[f].t, (unsigned long)nextEv[f].e,
             (int)nextEvN, nextEv[f].s);
  return sig;
}

// Night mode hours (config.h): on battery the clock stops its minute updates and shows a
// night face instead. Equal start and end hours switch it off.
bool isNight() {
  if (NIGHT_START_H == NIGHT_END_H || !timeValid()) return false;
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  return NIGHT_START_H < NIGHT_END_H ? (t.tm_hour >= NIGHT_START_H && t.tm_hour < NIGHT_END_H)
                                     : (t.tm_hour >= NIGHT_START_H || t.tm_hour < NIGHT_END_H);
}

void formatDate(const struct tm &t, char *out, size_t len) {
  static const char *DAYS[] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
  static const char *MONTHS[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  snprintf(out, len, "%s %s %d", DAYS[t.tm_wday], MONTHS[t.tm_mon], t.tm_mday);
}

// Prints `text` centred on the screen at baseline y, in the current font.
void printCentred(const char *text, int y) {
  int16_t bx, by;
  uint16_t bw, bh;
  display.getTextBounds(text, 0, 0, &bx, &by, &bw, &bh);
  display.setCursor((200 - (int)bw) / 2 - bx, y);
  display.print(text);
}

// Asks internet time servers for the time (once per boot; it then keeps itself up to date
// while WiFi is on). The chip's own clock carries the time through sleep.
void startTimeSync() {
  static bool started = false;
  if (started) return;
  started = true;
  sntp_set_time_sync_notification_cb([](struct timeval *) {
    timeSynced = true;
    lastSync = time(nullptr);
  });
  configTzTime(TZ_INFO, "pool.ntp.org", "time.google.com");
}

// "2:30" for a Unix time, in local time.
void fmtClock(uint32_t ts, char *out, size_t len) {
  time_t tt = ts;
  struct tm t;
  localtime_r(&tt, &t);
  snprintf(out, len, "%d:%02d", t.tm_hour % 12 ? t.tm_hour % 12 : 12, t.tm_min);
}

// "2:30 - 3:15" for an event today, "Fri 9:00" for one on another day.
void fmtSpan(const NextEv &ev, const struct tm &today, char *out, size_t len) {
  static const char *DAYS[] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
  char a[8], b[8];
  fmtClock(ev.t, a, sizeof(a));
  fmtClock(ev.e, b, sizeof(b));
  time_t tt = ev.t;
  struct tm t;
  localtime_r(&tt, &t);
  if (t.tm_yday != today.tm_yday) snprintf(out, len, "%s %s", DAYS[t.tm_wday], a);
  else snprintf(out, len, "%s - %s", a, b);
}

// "28 min" or "1h 05m".
void fmtMins(long mins, char *out, size_t len) {
  if (mins < 60) snprintf(out, len, "%ld min", mins);
  else snprintf(out, len, "%ldh %02ldm", mins / 60, mins % 60);
}

// `s` shortened until it is at most maxW pixels wide in the current font.
String fitText(String s, int maxW) {
  int16_t bx, by;
  uint16_t bw, bh;
  for (;;) {
    display.getTextBounds(s, 0, 0, &bx, &by, &bw, &bh);
    if ((int)bw <= maxW || s.length() < 2) return s;
    s.remove(s.length() - 1);
  }
}

// Prints `text` centred on x = cx (or ending at x = right) at baseline y, in the current font.
void printAt(const char *text, int cx, int right, int y) {
  int16_t bx, by;
  uint16_t bw, bh;
  display.getTextBounds(text, 0, 0, &bx, &by, &bw, &bh);
  display.setCursor((right >= 0 ? right - (int)bw : cx - (int)bw / 2) - bx, y);
  display.print(text);
}

// Home screen: a small clock with the corner web and a spider on a thread (it lowers through
// the hour), a box with the calendar event that is on now (time left and a progress bar) or
// the next one, and up to three later events with their times.
void drawClock(bool full) {
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  bool valid = timeValid();
  clockShown = valid ? t.tm_hour * 60 + t.tm_min : -1;
  if (valid && t.tm_min == 0) full = true; // hourly full refresh clears e-paper ghosting
  nightShown = false;
  int pct = batteryPct(batteryMv());
  strlcpy(clockEv, nextEvent(), sizeof(clockEv));

  char hm[8] = "--:--", date[32] = "Syncing time", day[20] = "";
  if (valid) {
    snprintf(hm, sizeof(hm), "%d:%02d", t.tm_hour % 12 ? t.tm_hour % 12 : 12, t.tm_min);
    formatDate(t, day, sizeof(day));
    snprintf(date, sizeof(date), "%s  %d%%%s", day, pct, onHotspot ? " H" : ""); // H = on the phone hotspot
  }
  uint32_t nowS = now;
  int f = valid ? featuredEvent(nowS) : -1;
  bool running = f >= 0 && nextEv[f].t <= nowS;
  // Free day: nothing is on now and nothing else starts today. With a personal picture built
  // in (free_day_image.h) the home screen then shows that instead of the event box.
  bool freeDay = valid && !running;
  if (freeDay && f >= 0) {
    time_t st = nextEv[f].t;
    struct tm s;
    localtime_r(&st, &s);
    freeDay = s.tm_yday != t.tm_yday;
  }
  char head[32] = "", span[24] = "";
  if (f >= 0) {
    char d[12];
    fmtMins(((long)(running ? nextEv[f].e : nextEv[f].t) - (long)nowS + 59) / 60, d, sizeof(d));
    if (running) snprintf(head, sizeof(head), "Now - %s left", d);
    else snprintf(head, sizeof(head), "Next - in %s", d);
    fmtSpan(nextEv[f], t, span, sizeof(span));
  }
  int spiderY = 16 + (valid ? t.tm_min : 0) * 18 / 59; // lowest at :59

  if (full) display.setFullWindow(); else display.setPartialWindow(0, 0, 200, 200);
  int16_t bx, by;
  uint16_t bw, bh;
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    if (freeDay && asset(freeDayPic).data) { // the picture down the right side, the clock top-left, tomorrow's first event bottom-left
      webBar = 0;
      drawWeb(199, 0, 62, 90, 180, 6, 5); // top-right corner; reaches the picture's thread, stops short of its arms
      webBar = BAR_H;
      display.drawBitmap(200 - freeDayPic.w, 0, freeDayPic.data, freeDayPic.w, freeDayPic.h, GxEPD_BLACK);
      display.setTextColor(GxEPD_BLACK);
      display.setFont(&FreeSansBold18pt7b);
      display.getTextBounds(hm, 0, 0, &bx, &by, &bw, &bh);
      display.setCursor(2 - bx, 34);
      display.print(hm);
      display.setFont(NULL);
      display.setCursor(2 + bw + 4, 12);
      display.print(t.tm_hour < 12 ? "AM" : "PM");
      display.setCursor(3, 62);
      display.print(String(pct) + "%" + (onHotspot ? " H" : ""));
      display.setFont(&FreeSans9pt7b);
      display.setCursor(2, 54);
      display.print(day);
      display.setFont(&FreeSansBold9pt7b);
      display.setCursor(2, 150);
      display.print("Free day");
      if (f >= 0) {
        display.setFont(&FreeSans9pt7b);
        display.setCursor(2, 172);
        display.print(span);
        display.setCursor(2, 191);
        display.print(fitText(nextEv[f].s, 100));
      }
      continue;
    }
    webBar = 0;
    drawWeb(0, 0, 40, 0, 90, 5, 4); // top-left corner
    webBar = BAR_H;
    display.drawLine(180, 0, 180, spiderY - 4, GxEPD_BLACK); // thread
    drawSpider(180, spiderY, 2, GxEPD_BLACK);

    display.setTextColor(GxEPD_BLACK);
    display.setFont(&FreeSansBold18pt7b);
    display.getTextBounds(hm, 0, 0, &bx, &by, &bw, &bh);
    int timeX = 92 - (int)bw / 2 - bx;
    display.setCursor(timeX, 36);
    display.print(hm);
    if (valid) {
      display.setFont(NULL); // AM / PM, small, beside the top of the digits
      display.setCursor(timeX + bx + bw + 4, 12);
      display.print(t.tm_hour < 12 ? "AM" : "PM");
    }
    display.setFont(&FreeSans9pt7b);
    printAt(date, 92, -1, 56);

    // The event box.
    display.drawRect(4, 62, 192, 70, GxEPD_BLACK);
    display.drawRect(5, 63, 190, 68, GxEPD_BLACK);
    if (f < 0) {
      printAt(valid ? "Nothing scheduled" : "Waiting for WiFi", 100, -1, 102);
    } else {
      display.setCursor(12, 79);
      display.print(head);
      display.setFont(&FreeSansBold9pt7b);
      display.setCursor(12, 97);
      display.print(fitText(nextEv[f].s, 176));
      display.setFont(&FreeSans9pt7b);
      display.setCursor(12, 114);
      display.print(span);
      if (running) { // how far through the event we are
        long len = (long)nextEv[f].e - (long)nextEv[f].t;
        long done = len > 0 ? ((long)nowS - (long)nextEv[f].t) * 174 / len : 0;
        display.drawRect(12, 120, 176, 6, GxEPD_BLACK);
        display.fillRect(13, 121, constrain(done, 0L, 174L), 4, GxEPD_BLACK);
      }
    }

    // Later events: title on the left, times on the right.
    int row = 0;
    for (int i = 0; i < nextEvN && row < 3 && f >= 0; i++) {
      if (i == f || nextEv[i].e <= nowS || nextEv[i].t < nextEv[f].t) continue;
      int y = 149 + row * 21;
      char when[24];
      fmtSpan(nextEv[i], t, when, sizeof(when));
      display.setFont(&FreeSans9pt7b);
      display.getTextBounds(when, 0, 0, &bx, &by, &bw, &bh);
      printAt(when, 0, 196, y);
      display.setFont(&FreeSansBold9pt7b);
      display.setCursor(4, y);
      display.print(fitText(nextEv[i].s, 196 - (int)bw - 4 - 8));
      if (row) display.drawFastHLine(4, y - 15, 192, GxEPD_BLACK);
      row++;
    }
  } while (display.nextPage());
  display.hibernate(); // the panel keeps its picture memory, so the next update can be partial
}

// Night face: shown on battery during the night hours, when the minute updates are paused.
void drawNight() {
  nightShown = true;
  clockShown = -2;
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  char date[20], back[28];
  formatDate(t, date, sizeof(date));
  snprintf(back, sizeof(back), "Clock is back at %d %s", NIGHT_END_H % 12 ? NIGHT_END_H % 12 : 12,
           NIGHT_END_H % 24 < 12 ? "AM" : "PM");
  display.setFullWindow(); // it stays up for hours, so make it crisp
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    webBar = 0;
    drawWeb(199, 0, 64, 90, 180, 6, 5);
    webBar = BAR_H;
    display.drawLine(48, 0, 48, 66, GxEPD_BLACK);
    drawSpider(48, 70, 2, GxEPD_BLACK);
    display.setTextColor(GxEPD_BLACK);
    display.setFont(&FreeSansBold9pt7b);
    display.setCursor(74, 66);
    display.print("z");
    display.setCursor(84, 50);
    display.print("Z");
    display.setCursor(96, 32);
    display.print("Z");
    printCentred("Night mode", 118);
    display.setFont(&FreeSans9pt7b);
    printCentred(back, 140);
    printCentred("BOOT shows the time", 160);
    display.fillRect(0, 170, 200, 30, GxEPD_BLACK);
    display.setTextColor(GxEPD_WHITE);
    display.setFont(&FreeSansBold9pt7b);
    printCentred(date, 190);
  } while (display.nextPage());
  display.hibernate();
}

// The access point joined last time. Kept in RTC memory across deep sleep and in flash
// (NVS) across restarts and power-offs, so a join can skip the slow, unreliable scan.
RTC_DATA_ATTR uint8_t apChannel = 0;
RTC_DATA_ATTR uint8_t apBssid[6];
uint32_t savedNet[4] = {0, 0, 0, 0}; // address, gateway, mask, DNS from the last join (0 = none)
volatile bool associated = false;    // linked to the access point (an address may still be pending)
volatile int lastDiscReason = 0; // most recent WiFi disconnect reason code, for diagnostics
int joinAttempts = 0;            // attempts the last join needed

// While the board is busy joining WiFi it still answers BOOT, drawing the next screen from
// what it has cached. Off until the display is ready (and during the clock's minute tick).
bool busyPoll = false;
bool drawCached(int i);
void drawMessage(const String &title, const String &body);

void pollBootWhileBusy() {
  if (!busyPoll || digitalRead(BTN_BOOT) != LOW) return;
  delay(30);
  if (digitalRead(BTN_BOOT) != LOW) return;
  current = (current + 1) % NUM_SCREENS;
  lastActivity = millis();
  if (!drawCached(current)) drawMessage("WEBNOTE", "Loading...");
  while (digitalRead(BTN_BOOT) == LOW) delay(10);
}

bool connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  if (!wifiSsid.length()) return false; // a wireless build on a board never set up over USB
  Serial.printf("WiFi: connecting to %s\n", wifiSsid.c_str());
  static bool once = false;
  if (!once) {
    once = true;
    WiFi.onEvent(
        [](WiFiEvent_t, WiFiEventInfo_t info) {
          int r = info.wifi_sta_disconnected.reason;
          associated = false;
          Serial.printf("WiFi: disconnect event, reason %d at %lu ms\n", r, millis());
          if (r != 8) lastDiscReason = r; // 8 is our own "leaving" when the radio is restarted
        },
        ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
    WiFi.onEvent(
        [](WiFiEvent_t, WiFiEventInfo_t) {
          associated = true;
          Serial.printf("WiFi: associated at %lu ms\n", millis());
        },
        ARDUINO_EVENT_WIFI_STA_CONNECTED);
    Preferences prefs;
    prefs.begin("webnote", true);
    if (!apChannel && prefs.getBytes("bssid", apBssid, 6) == 6) apChannel = prefs.getUChar("chan", 0);
    prefs.getBytes("net", savedNet, sizeof(savedNet));
    prefs.end();
  }
  WiFi.persistent(false);
  // This router associates quickly but can take a long time to hand out an address and start
  // passing traffic. So: (1) reuse the address it gave last time, which skips that wait, and
  // (2) once associated, keep waiting rather than restarting the radio, which resets the wait.
  unsigned long start = millis();
  for (int attempt = 0; attempt < 4 && WiFi.status() != WL_CONNECTED; attempt++) {
    if (attempt) {
      Serial.printf("WiFi: status %d, restarting radio (attempt %d)\n", WiFi.status(), attempt + 1);
      WiFi.disconnect(true);
      WiFi.mode(WIFI_OFF);
      delay(300);
    }
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false); // radio power-save adds up to ~300 ms per request; revisit for battery
    // Even tries go straight to the remembered access point, which skips the scan.
    // Odd tries search normally, in case the access point has changed.
    joinAttempts = attempt + 1;
    associated = false;
    // Which network this try is for. Without a hotspot: home, alternating direct and search.
    // With one: home direct, hotspot, home search, hotspot. WIFI_PREFER_HOTSPOT (config.h)
    // puts the hotspot first, for testing it at home.
    bool hot = hasHotspot && ((attempt % 2 == 1) != (bool)WIFI_PREFER_HOTSPOT);
    bool direct = !hot && apChannel && (hasHotspot ? attempt < 2 : attempt % 2 == 0);
    if (direct && savedNet[0]) // last known address, gateway, mask, DNS: no waiting on the router
      WiFi.config(IPAddress(savedNet[0]), IPAddress(savedNet[1]), IPAddress(savedNet[2]), IPAddress(savedNet[3]));
    else
      WiFi.config(IPAddress((uint32_t)0), IPAddress((uint32_t)0), IPAddress((uint32_t)0)); // ask the router
    if (hot) WiFi.begin(wifiSsid2.c_str(), wifiPass2.c_str());
    else if (direct) WiFi.begin(wifiSsid.c_str(), wifiPass.c_str(), apChannel, apBssid);
    else WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
    unsigned long t0 = millis();
    // 9 s to associate; if associated, up to 35 s for an address before starting over.
    while (WiFi.status() != WL_CONNECTED && millis() - t0 < (associated ? 35000UL : 9000UL)) {
      delay(50);
      pollBootWhileBusy();
    }
  }
  Serial.printf("WiFi: join took %lu ms, %d attempts, last disconnect reason %d\n", millis() - start,
                joinAttempts, lastDiscReason);
  onHotspot = hasHotspot && WiFi.status() == WL_CONNECTED && WiFi.SSID() == wifiSsid2;
  // Only the home network's details are remembered; a phone hotspot changes them often.
  if (WiFi.status() == WL_CONNECTED && WiFi.BSSID() && !onHotspot) {
    uint8_t ch = WiFi.channel();
    uint32_t net[4] = {(uint32_t)WiFi.localIP(), (uint32_t)WiFi.gatewayIP(), (uint32_t)WiFi.subnetMask(),
                       (uint32_t)WiFi.dnsIP()};
    // New access point or address: remember it (flash is only written when something changed).
    if (ch != apChannel || memcmp(apBssid, WiFi.BSSID(), 6) || memcmp(net, savedNet, sizeof(net))) {
      apChannel = ch;
      memcpy(apBssid, WiFi.BSSID(), 6);
      memcpy(savedNet, net, sizeof(net));
      Preferences prefs;
      prefs.begin("webnote", false);
      prefs.putBytes("bssid", apBssid, 6);
      prefs.putUChar("chan", apChannel);
      prefs.putBytes("net", savedNet, sizeof(savedNet));
      prefs.end();
    }
  }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.printf("WiFi: failed, status %d\n", WiFi.status());
    return false;
  }
  Serial.printf("WiFi: connected, IP %s, RSSI %d\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  startTimeSync();
  return true;
}

// Every screen's last server reply is kept in RAM, so a button press can draw
// straight away without waiting for WiFi or the server.
String cacheRaw[NUM_SCREENS];
unsigned long cacheAt[NUM_SCREENS];
// The to-do and habits replies are also kept in the chip's sleep memory, so after a wake
// they can be shown at once, before WiFi is back.
const int RTC_CACHE_LEN = 1536;
RTC_DATA_ATTR char rtcCache[3][RTC_CACHE_LEN]; // [0] = to-dos, [1] = week, [2] = habits; empty string = none
// A cached screen younger than this is not re-fetched on a press. Every fetch over https
// costs a second or more, so pages come from the cache; refreshAll keeps it current.
const unsigned long FRESH_MS = REFRESH_MS;

// Optional second server address (secrets.h), used on the phone hotspot, where the home
// address cannot be reached. It is an https:// address on the public internet.
// A cloud (https) SERVER_URL works on every network, so then the second address is not used.
String serverBase() {
  return (onHotspot && serverUrl2.length() && !serverUrl.startsWith("https://")) ? serverUrl2 : serverUrl;
}

// Starts a request to the server. For https the server's certificate is checked against the
// Let's Encrypt roots, so the device token is never sent to an impostor.
// Host and port of a plain-http server address ("http://192.168.1.227:8000"). False for https.
bool plainServer(String &host, uint16_t &port) {
  String base = serverBase();
  if (!base.startsWith("http://")) return false;
  int hostEnd = base.indexOf('/', 7);
  String hostPort = base.substring(7, hostEnd < 0 ? base.length() : hostEnd);
  int colon = hostPort.indexOf(':');
  host = colon < 0 ? hostPort : hostPort.substring(0, colon);
  port = colon < 0 ? 80 : hostPort.substring(colon + 1).toInt();
  return true;
}

// The connection for voice uploads over plain http, opened with Nagle's algorithm off. With it
// on, each small packet waited for Windows' delayed ACK and an 80 KB recording took ~20 s to
// send (about 3 KB/s) while downloads ran at ~300 KB/s. voiceNote opens it while the user is
// still speaking (uploadWarmTask), so a slow first contact overlaps the recording.
WiFiClient uploadClient;
bool openUploadClient(uint32_t timeoutMs) {
  if (uploadClient.connected()) return true;
  uploadClient.stop();
  String host;
  uint16_t port;
  if (!plainServer(host, port)) return false;
  if (!uploadClient.connect(host.c_str(), port, timeoutMs)) return false;
  uploadClient.setNoDelay(true);
  return true;
}

// Keep-alive: on this router the board stayed joined but could not be reached for ~15 s after
// a quiet spell (pings from the laptop lost, the router fine), so the first request after idle
// failed or crawled. While WiFi is up, a tiny UDP packet to the server every KEEPALIVE_MS keeps
// the path in use. The laptop's firewall drops it; port 9 is "discard".
void keepAlive() {
  static unsigned long last = 0;
  if (KEEPALIVE_MS == 0 || WiFi.status() != WL_CONNECTED || millis() - last < KEEPALIVE_MS) return;
  last = millis();
  String host;
  uint16_t port;
  if (!plainServer(host, port)) return;
  static WiFiUDP udp;
  if (udp.beginPacket(host.c_str(), 9)) {
    udp.write((const uint8_t *)"k", 1);
    udp.endPacket();
  }
}

// `bulk` is for voice uploads over plain http: it uses uploadClient (see above). Returns false
// if that connection could not be opened, so the caller can retry without a second wait.
bool httpBegin(HTTPClient &http, const String &path, bool bulk = false) {
  String url = serverBase() + path;
  if (!url.startsWith("https://")) {
    if (bulk) {
      if (!openUploadClient(3000)) return false;
      http.begin(uploadClient, url); // HTTPClient reuses a client that is already connected
      return true;
    }
    http.begin(url);
    return true;
  }
  static WiFiClientSecure tls;
  tls.setCACert(LE_ROOTS);
  tls.setHandshakeTimeout(8); // seconds; the default lets a stalled connection freeze the board for two minutes
  // Certificates carry dates, so the check needs the clock to be set first.
  for (unsigned long t0 = millis(); !timeValid() && millis() - t0 < 8000;) delay(100);
  http.setConnectTimeout(6000); // the internet is slower than the home network
  http.setTimeout(10000);
  http.begin(tls, url);
  return true;
}

// Draws screen i from the cache. Returns false if there is nothing usable cached.
bool drawCached(int i) {
  if (i == CLOCK) {
    drawClock(false);
    return true;
  }
  JsonDocument doc;
  if (!cacheRaw[i].length() || deserializeJson(doc, cacheRaw[i])) return false;
  unsigned long t0 = millis();
  if (i == HABITS) {
    habitN = 0;
    if (doc["habits"].is<JsonArrayConst>()) {
      drawHabits(doc);
      return true;
    }
  }
  if (i == WEEK && doc["days"].is<JsonArrayConst>()) {
    drawWeek(doc);
    return true;
  }
  showBattery = true;
  String title = doc["title"] | "WEBNOTE";
  if (i == TODOS) {
    JsonArrayConst items = doc["items"].as<JsonArrayConst>();
    todoN = min((int)doc["ids"].size(), (int)items.size());
    if (todoSel >= todoN) todoSel = todoN - 1; // after ticking the last one, stay on the new last (or none)
    for (int k = max(0, todoN - (int)(doc["done"] | 0)); k < todoN && k < 32; k++)
      itemDone |= 1UL << k; // the last "done" items are the ones finished today
    pageTodos(doc["body"] | "", items);
    if (todoSel >= 0) // the page follows the cursor
      for (todoPage = 0; todoPage + 1 < todoPages && todoStart[todoPage + 1] <= todoSel;) todoPage++;
    if (todoPage >= todoPages) todoPage = todoPages - 1;
    itemFirst = todoStart[todoPage];
    itemEnd = todoStart[todoPage + 1];
    if (todoPages > 1) title += " " + String(todoPage + 1) + "/" + String(todoPages);
  }
  itemSel = i == TODOS ? todoSel : -1;
  itemLines = i == TODOS ? TODO_LINES : 2;
  drawScreen(title, doc["body"] | "", doc["items"].as<JsonArrayConst>());
  itemLines = 2;
  itemSel = -1;
  itemDone = 0;
  itemFirst = 0;
  itemEnd = 1000;
  Serial.printf("draw %d: %lu ms\n", i, millis() - t0);
  return true;
}

// Fetches screen i into the cache. Returns the HTTP code (0 = no WiFi, <0 = no server,
// -100 = reply was not JSON). `changed` says whether the reply differs from the cached one.
void updateWorks();
int fetchScreen(int i, bool &changed) {
  changed = false;
  if (!connectWiFi()) return 0;
  int code = 0;
  String payload;
  // Short timeouts and spaced retries: the first request right after WiFi joins (for
  // example after waking) can fail outright, and a lost reply should not freeze the buttons.
  for (int attempt = 0; attempt < 5 && code != 200; attempt++) {
    if (attempt) {
      fetchFails++;
      lastFailCode = code;
      for (unsigned long w0 = millis(); millis() - w0 < 600UL * attempt;) {
        delay(20);
        pollBootWhileBusy();
      }
    }
    unsigned long t0 = millis();
    HTTPClient http;
    http.setConnectTimeout(3000);
    http.setTimeout(4000);
    httpBegin(http, PATHS[i]);
    http.addHeader("X-Device-Token", deviceToken);
    // Battery reading and whether a computer is on the USB cable, for the server log.
    http.addHeader("X-Battery-Mv", String(batteryMv()));
    http.addHeader("X-Usb-Host", usbHostPresent() ? "1" : "0");
    // f = failed fetch attempts since boot, e = the last failure's HTTP client code
    // j = attempts the WiFi join needed, d = last WiFi disconnect reason, c = channel
    http.addHeader("X-Boot", bootInfo + " f" + String(fetchFails) + " e" + String(lastFailCode) + " j" +
                                 String(joinAttempts) + " d" + String(lastDiscReason) + " c" + String(apChannel));
    code = http.GET();
    payload = code > 0 ? http.getString() : "";
    http.end();
    Serial.printf("GET %s -> %d in %lu ms\n", PATHS[i], code, millis() - t0);
  }
  if (code != 200) return code;
  JsonDocument doc;
  if (deserializeJson(doc, payload)) return -100;
  updateWorks();
  changed = payload != cacheRaw[i];
  if (i >= TODOS && i < NUM_SCREENS && (changed || !rtcCache[i - TODOS][0])) {
    if (payload.length() < (unsigned)RTC_CACHE_LEN) strcpy(rtcCache[i - TODOS], payload.c_str());
    else rtcCache[i - TODOS][0] = 0;
  }
  cacheRaw[i] = payload;
  cacheAt[i] = millis();
  return 200;
}

// Fetches the upcoming events for the clock face. Keeps trying for up to `budgetMs`, because
// right after a WiFi join this router can take a while to pass traffic. Returns true on success.
bool fetchNextEvents(unsigned long budgetMs) {
  if (!connectWiFi()) return false;
  for (unsigned long t0 = millis();;) {
    HTTPClient http;
    http.setConnectTimeout(3000);
    http.setTimeout(9000); // the calendar lookup behind this can be slow
    httpBegin(http, "/v1/next");
    http.addHeader("X-Device-Token", deviceToken);
    int code = http.GET();
    String payload = code == 200 ? http.getString() : "";
    http.end();
    Serial.printf("GET /v1/next -> %d\n", code);
    if (code == 200) {
      JsonDocument doc;
      if (deserializeJson(doc, payload) || !(doc["ok"] | false)) return false; // keep the old list
      int k = 0;
      for (JsonObjectConst e : doc["events"].as<JsonArrayConst>()) {
        if (k >= 6) break;
        nextEv[k].t = e["t"] | 0;
        nextEv[k].e = e["e"] | 0;
        if (nextEv[k].e <= nextEv[k].t) nextEv[k].e = nextEv[k].t + 1800; // no end given: assume half an hour
        strlcpy(nextEv[k].s, e["s"] | "", sizeof(nextEv[k].s));
        k++;
      }
      nextEvN = k;
      return true;
    }
    if (millis() - t0 >= budgetMs) return false;
    delay(1000);
  }
}

// Flips today for habit `idx` on the server (which writes it to Notion) and redraws the
// screen from the server's reply.
void toggleHabit(int idx) {
  int code = 0;
  String payload;
  if (connectWiFi()) {
    HTTPClient http;
    http.setConnectTimeout(3000);
    http.setTimeout(12000); // the server waits on Notion, which can take a few seconds
    httpBegin(http, "/v1/habits/toggle?i=" + String(idx));
    http.addHeader("X-Device-Token", deviceToken);
    code = http.POST("");
    payload = code == 200 ? http.getString() : "";
    http.end();
    Serial.printf("POST habit toggle %d -> %d\n", idx, code);
  }
  JsonDocument doc;
  if (code == 200 && !deserializeJson(doc, payload)) {
    cacheRaw[HABITS] = payload;
    cacheAt[HABITS] = millis();
    if (payload.length() < (unsigned)RTC_CACHE_LEN) strcpy(rtcCache[HABITS - TODOS], payload.c_str());
  } else {
    drawMessage("Habits", code == 0 ? "No WiFi. Not saved." : "Could not save. Try again.");
    delay(1500);
  }
  drawCached(HABITS);
}

int fetchScreen(int i, bool &changed);

// Marks to-do `idx` on the screen as done on the server (which writes it to Notion), or as
// open again if it is a crossed-off one, then fetches the list again so the screen shows
// what is really stored.
void completeTodo(int idx) {
  JsonDocument doc;
  String id;
  bool undo = false;
  if (!deserializeJson(doc, cacheRaw[TODOS])) {
    id = doc["ids"][idx].as<String>();
    undo = idx >= (int)doc["items"].size() - (int)(doc["done"] | 0); // a crossed-off one: open it again
  }
  int code = 0;
  if (id.length() && id != "null" && connectWiFi()) {
    HTTPClient http;
    http.setConnectTimeout(3000);
    http.setTimeout(12000); // the server waits on Notion
    httpBegin(http, "/v1/todos/" + id + (undo ? "/done?undo=1" : "/done"));
    http.addHeader("X-Device-Token", deviceToken);
    code = http.POST("");
    http.end();
    Serial.printf("POST todo done %d -> %d\n", idx, code);
  }
  bool changed;
  todoSel = -1; // one tick per cursor: the next one needs the cursor brought up again
  if (code == 200) {
    fetchScreen(TODOS, changed);
  } else {
    drawMessage("To-dos", code == 0 ? "No WiFi. Not saved." : "Could not save. Try again.");
    delay(1500);
  }
  drawCached(TODOS);
}

void drawFetchError(int code) {
  if (code == 0) drawMessage("No WiFi", wifiSsid.length() ? "Could not join " + wifiSsid + ". Check secrets.h. 2.4 GHz only."
                                                     : String("No WiFi settings. Flash once over USB."));
  else if (code == -100) drawMessage("Bad reply", "Server reply was not JSON.");
  else if (code < 0) drawMessage("No server", String("Cannot reach ") + serverBase() + ". Is it running? Firewall?");
  else drawMessage("Server error", code == 401 ? "Device token rejected." : "HTTP " + String(code));
}

// Re-fetches screen i and redraws only if it is the one showing and its content changed.
// If the fetch fails but an older copy is cached, the older copy stays on screen.
void refreshScreen(int i, bool forceDraw) {
  if (i == CLOCK) { // nothing to fetch; it only needs the time
    if (i == current && forceDraw) {
      if (!timeValid() && connectWiFi())
        for (unsigned long t0 = millis(); !timeValid() && millis() - t0 < 8000;) delay(100);
      drawClock(true);
    }
    return;
  }
  bool changed;
  int code = fetchScreen(i, changed);
  lastCode = code;
  if (i != current) return;
  if (code == 200) {
    if (changed || forceDraw) drawCached(i);
  } else if (!cacheRaw[i].length()) {
    drawFetchError(code);
  } else if (forceDraw) {
    drawCached(i);
  }
}

// ---- updates ----
// GitHub builds the firmware on every push that changes it and numbers each build
// (FW_VERSION); the server passes on the newest (/v1/firmware). When it is newer than this
// one and the battery can take it, the board downloads it into its other app slot, checks
// it, and restarts into it. A new version that has not reached the server after 3 restarts
// (crashes count, sleep wakes do not) is rolled back, and that version is not tried again.
RTC_DATA_ATTR time_t updateCheckedAt = 0;
const time_t UPDATE_EVERY_S = 6 * 3600;

void updateBootCheck(bool restart) {
  Preferences p;
  p.begin("ota", false);
  if (!restart || !p.getUChar("trial", 0)) {
    p.end();
    return;
  }
  uint8_t boots = p.getUChar("boots", 0) + 1;
  p.putUChar("boots", boots);
  if (boots <= 3) {
    p.end();
    return;
  }
  String prev = p.getString("prev", "");
  p.putUInt("bad", FW_VERSION);
  p.putUChar("trial", 0);
  p.end();
  const esp_partition_t *part =
      esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_ANY, prev.c_str());
  Serial.printf("Update: v%d never reached the server, going back to %s\n", FW_VERSION, prev.c_str());
  if (part && esp_ota_set_boot_partition(part) == ESP_OK) ESP.restart();
}

// A screen came from the server: a version on trial has proved itself.
void updateWorks() {
  static bool done = false;
  if (done) return;
  done = true;
  Preferences p;
  p.begin("ota", false);
  if (p.getUChar("trial", 0)) {
    p.putUChar("trial", 0);
    p.putUChar("boots", 0);
    Serial.printf("Update: v%d works\n", FW_VERSION);
  }
  p.end();
}

bool downloadUpdate(uint32_t size, const String &md5) {
  HTTPClient http;
  if (!httpBegin(http, "/v1/firmware.bin")) return false;
  http.setTimeout(20000);
  http.addHeader("X-Device-Token", deviceToken);
  int code = http.GET();
  bool ok = false;
  if (code == 200 && Update.begin(size)) {
    if (md5.length() == 32) Update.setMD5(md5.c_str());
    size_t got = Update.writeStream(*http.getStreamPtr());
    ok = got == size && Update.end(); // end() checks the MD5 and that the image is valid
    if (!ok) {
      Serial.printf("Update: got %u of %u bytes, error %u\n", (unsigned)got, size, Update.getError());
      Update.abort();
    }
  }
  http.end();
  return ok;
}

void checkForUpdate() {
  time_t now = time(nullptr);
  if (!timeValid() || (updateCheckedAt && now - updateCheckedAt < UPDATE_EVERY_S)) return;
  if (!usbHostPresent() && batteryPct(batteryMv()) < 50) return; // a slow download on a low battery
  updateCheckedAt = now;
  HTTPClient http;
  if (!httpBegin(http, "/v1/firmware")) return;
  http.addHeader("X-Device-Token", deviceToken);
  int code = http.GET();
  String body = code == 200 ? http.getString() : "";
  http.end();
  JsonDocument doc;
  if (code != 200 || deserializeJson(doc, body)) return;
  uint32_t ver = doc["version"] | 0, size = doc["size"] | 0;
  String md5 = doc["md5"] | "";
  Preferences p;
  p.begin("ota", true);
  uint32_t bad = p.getUInt("bad", 0);
  p.end();
  Serial.printf("Update: running v%d, server has v%u\n", FW_VERSION, ver);
  if (ver <= FW_VERSION || ver == bad || !size) return;
  drawMessage("Updating", "New firmware (v" + String(ver) + "). About a minute. Keep it near WiFi.");
  if (!downloadUpdate(size, md5)) {
    drawMessage("Update failed", "Keeping this version. It will try again later.");
    delay(2500);
    if (!drawCached(current)) drawClock(true);
    return;
  }
  p.begin("ota", false);
  p.putUChar("trial", 1);
  p.putUChar("boots", 0);
  p.putString("prev", esp_ota_get_running_partition()->label);
  p.end();
  drawMessage("Updated", "Now on v" + String(ver) + ". Restarting...");
  delay(800);
  ESP.restart();
}

// Fetches every screen. The one showing is done first so it appears soonest.
void refreshAll(bool forceDraw) {
  lastFetch = millis();
  int first = current; // `current` can change while this runs, if BOOT is pressed
  lastCode = 200;
  refreshScreen(first, forceDraw);
  for (int i = 0; i < NUM_SCREENS; i++) {
    // No WiFi or no server (for example on a hotspot, away from the server): the other
    // screens would only fail the same way, slowly, so stop and keep what is remembered.
    if (lastCode <= 0) break;
    if (i != first) refreshScreen(i, i == current && !cacheRaw[i].length());
  }
  // The home screen redraws itself when its events change. Right after a WiFi join the
  // first request can fail, so this one gets a few seconds of retries.
  if (WiFi.status() == WL_CONNECTED && lastCode > 0) fetchNextEvents(6000);
  if (lastCode == 200) checkForUpdate();
}

// ---- sleep ----
// Which level PWR reads while pressed (0 or 1). Learned from the first press, kept across sleep.
RTC_DATA_ATTR int8_t pwrActive = -1;
RTC_DATA_ATTR uint16_t sleepCount = 0;

// The picture left on the e-paper while the board sleeps. E-paper holds it with no power.
void drawSleepScreen() {
  display.setFullWindow(); // full refresh, so the image that stays is crisp
  display.firstPage();
  do {
    display.fillScreen(GxEPD_WHITE);
    if (asset(sleepPic).data) {
      display.drawBitmap(0, 0, sleepPic.data, 200, 200, GxEPD_BLACK); // full-screen picture, no text
      continue;
    }
    // No personal picture: draw a web and a dozing spider instead.
    webBar = 0;
    drawWeb(0, 0, 150, 0, 90, 6, 6);
    webBar = BAR_H;
    display.fillRect(131, 0, 3, 78, GxEPD_WHITE); // clear the web behind the thread
    display.drawLine(132, 0, 132, 78, GxEPD_BLACK);
    drawSpider(132, 88, 3, GxEPD_BLACK);
    display.setTextColor(GxEPD_BLACK);
    display.setFont(&FreeSansBold9pt7b);
    display.setCursor(162, 62);
    display.print("z");
    display.setCursor(172, 46);
    display.print("Z");
    display.setCursor(184, 28);
    display.print("Z");
  } while (display.nextPage());
  display.hibernate();
}

// Battery drain log: voltage and time when a sleep began, reported to the server at the next
// full wake (the "z" part of the boot line), so each kind of sleep can be measured.
RTC_DATA_ATTR uint8_t sleepKind = 0; // 0 none, 1 sleep picture, 2 clock naps
RTC_DATA_ATTR int16_t sleepMv = 0;
RTC_DATA_ATTR time_t sleepAt = 0;

// Pins that must not float while asleep. The speaker amplifier's enable pin is held off:
// left floating it could switch the amplifier on, which draws several milliamps.
void holdQuietPins() {
  pinMode(AUDIO_PA, OUTPUT);
  digitalWrite(AUDIO_PA, LOW);
  gpio_hold_en((gpio_num_t)AUDIO_PA);
}

// Shows the sleep picture, then deep-sleeps until PWR is pressed again.
// `activeLevel` is what PWR read while it was pressed.
void goToSleep(int activeLevel) {
  pwrActive = activeLevel;
  sleepCount++;
  sleepKind = 1;
  sleepMv = batteryMv();
  sleepAt = time(nullptr);
  Serial.printf("Sleeping. PWR reads %d when pressed.\n", activeLevel);
  drawSleepScreen();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);

  digitalWrite(EPD_PWR, HIGH); // panel rail off; the image stays
  // Pin states are lost in deep sleep unless held. The battery latch must stay HIGH.
  gpio_hold_en((gpio_num_t)VBAT_LATCH);
  gpio_hold_en((gpio_num_t)EPD_PWR);
  gpio_hold_en((gpio_num_t)AUDIO_PWR);
  holdQuietPins();
  gpio_deep_sleep_hold_en();

  if (activeLevel == 0) { rtc_gpio_pulldown_dis((gpio_num_t)BTN_PWR); rtc_gpio_pullup_en((gpio_num_t)BTN_PWR); }
  else                  { rtc_gpio_pullup_dis((gpio_num_t)BTN_PWR); rtc_gpio_pulldown_en((gpio_num_t)BTN_PWR); }
  esp_sleep_enable_ext0_wakeup((gpio_num_t)BTN_PWR, activeLevel);
  // BOOT wakes it too. Its polarity is certain (LOW when pressed), so this still works
  // even if the PWR level above was learned or guessed wrongly.
  rtc_gpio_pulldown_dis((gpio_num_t)BTN_BOOT);
  rtc_gpio_pullup_en((gpio_num_t)BTN_BOOT);
  esp_sleep_enable_ext1_wakeup(1ULL << BTN_BOOT, ESP_EXT1_WAKEUP_ANY_LOW);
  Serial.flush();
  esp_deep_sleep_start();
}

// Clock nap: deep sleep until the next minute, with the clock left on screen. A timer wake
// redraws the time and naps again (see clockTick). BOOT wakes fully to the to-do list; PWR
// goes to the sleep picture. The panel stays powered so it remembers its picture, which is
// what lets the next update be a quick partial one.
RTC_DATA_ATTR bool napping = false;

void clockNap() {
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  napping = true;
  bool night = isNight();
  if (night && !nightShown) drawNight();
  if (sleepKind != 2) { // first nap of a run; the minute ticks in between keep this
    sleepKind = 2;
    sleepMv = batteryMv();
    sleepAt = time(nullptr);
  }
  // The panel stays powered, so give its other inputs a steady level too: floating inputs
  // on a powered chip waste current.
  SPI.end();
  for (int pin : {EPD_SCLK, EPD_MOSI, EPD_DC}) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
    gpio_hold_en((gpio_num_t)pin);
  }
  gpio_hold_en((gpio_num_t)VBAT_LATCH);
  gpio_hold_en((gpio_num_t)EPD_PWR);
  gpio_hold_en((gpio_num_t)EPD_RST);
  gpio_hold_en((gpio_num_t)EPD_CS);
  gpio_hold_en((gpio_num_t)AUDIO_PWR);
  holdQuietPins();
  gpio_deep_sleep_hold_en();

  int active = pwrActive >= 0 ? pwrActive : 0; // PWR is LOW when pressed on this board
  if (active == 0) { rtc_gpio_pulldown_dis((gpio_num_t)BTN_PWR); rtc_gpio_pullup_en((gpio_num_t)BTN_PWR); }
  else             { rtc_gpio_pullup_dis((gpio_num_t)BTN_PWR); rtc_gpio_pulldown_en((gpio_num_t)BTN_PWR); }
  esp_sleep_enable_ext0_wakeup((gpio_num_t)BTN_PWR, active);
  rtc_gpio_pulldown_dis((gpio_num_t)BTN_BOOT);
  rtc_gpio_pullup_en((gpio_num_t)BTN_BOOT);
  esp_sleep_enable_ext1_wakeup(1ULL << BTN_BOOT, ESP_EXT1_WAKEUP_ANY_LOW);

  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  // Wake just after the minute turns; at night, just after night mode ends.
  uint64_t secs = 60 - t.tm_sec;
  if (night) {
    int hrs = (NIGHT_END_H - t.tm_hour + 24) % 24;
    secs = (uint64_t)(hrs ? hrs : 24) * 3600 - t.tm_min * 60 - t.tm_sec;
  }
  esp_sleep_enable_timer_wakeup(secs * 1000000ULL + 300000ULL);
  Serial.flush();
  esp_deep_sleep_start();
}

// Runs on a timer wake from a clock nap: redraw the time and nap again, without WiFi.
// Every TIME_RESYNC_S it also joins WiFi briefly to correct the chip's clock, which drifts,
// and to pick up new calendar events. During the night hours it goes straight back to sleep.
// Returns only if a computer is on the USB cable, so the board then stays awake for flashing.
void clockTick() {
  SPI.begin(EPD_SCLK, -1, EPD_MOSI, EPD_CS);
  display.init(0, false, 2, false); // false: the panel still holds the last picture
  display.setRotation(0);
  display.setTextWrap(false);
  time_t now = time(nullptr);
  struct tm t;
  localtime_r(&now, &t);
  if (t.tm_sec >= 55) delay((60 - t.tm_sec) * 1000 + 50); // woke a touch early: wait for the minute
  if (isNight()) clockNap(); // does not return
  if (now - lastSync > TIME_RESYNC_S) {
    lastSync = now; // also when it fails (out of range), so it is not retried every minute
    if (connectWiFi()) {
      // Also refresh the remembered to-do and habits screens, so they are current even if
      // the next button press happens away from WiFi. The first sync after night mode ends
      // is the "start of day" one.
      bool changed;
      if (fetchNextEvents(25000)) {
        for (int i = TODOS; i < NUM_SCREENS; i++) fetchScreen(i, changed);
      }
      for (unsigned long t0 = millis(); !timeSynced && millis() - t0 < 20000;) delay(100);
    }
  }
  drawClock(false);
  if (usbHostPresent()) return;
  clockNap();
}

// PWR press detection that does not assume a polarity: the level held steady for 2 s is
// "idle", and a press is a 30 ms - 2 s excursion away from it and back. Acts on release.
void checkPwrButton() {
  static int idle = pwrActive < 0 ? -1 : !pwrActive, last = -1;
  static unsigned long lastChange = 0;
  int lvl = digitalRead(BTN_PWR);
  if (lvl != last) {
    unsigned long held = millis() - lastChange;
    int was = last;
    last = lvl;
    // First reading after boot: PWR may still be held from the press that woke the board,
    // so back-date it; that hold then counts as "too long" and its release is ignored.
    lastChange = was == -1 ? millis() - 5000 : millis();
    if (was != -1 && idle != -1 && was != idle && lvl == idle && held >= 30 && held < 2000) goToSleep(was);
  } else if (millis() - lastChange >= 2000) {
    idle = lvl;
  }
}

// ---- audio (boot sound and voice notes) ----
I2SClass i2s;
volatile bool audioBusy = false; // the boot sound is still playing

void codecWrite(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(ES8311_ADDR);
  Wire.write(reg);
  Wire.write(val);
  Wire.endTransmission();
}

int codecRead(uint8_t reg) {
  Wire.beginTransmission(ES8311_ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return -1;
  if (Wire.requestFrom((int)ES8311_ADDR, 1) != 1) return -1;
  return Wire.read();
}

// Powers the audio circuit and sets the ES8311 up for 16 kHz, 16-bit sound clocked from MCLK
// (256 x the sample rate): playback, and with `mic` also the microphone input. Register
// values follow Espressif's es8311 driver. The speaker amplifier is left off.
// Returns the codec's chip ID (0x8311 expected) or 0 if it did not answer.
uint16_t audioBegin(bool mic) {
  digitalWrite(AUDIO_PWR, LOW);
  pinMode(AUDIO_PA, OUTPUT);
  digitalWrite(AUDIO_PA, LOW);
  delay(30);
  Wire.begin(I2C_SDA, I2C_SCL, 100000);
  int hi = codecRead(0xFD), lo = codecRead(0xFE);
  if (hi < 0 || lo < 0) return 0;

  i2s.setPins(I2S_BCLK, I2S_WS, I2S_DOUT, I2S_DIN, I2S_MCLK);
  if (!i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO)) return 0;

  codecWrite(0x00, 0x1F); // reset
  delay(20);
  codecWrite(0x00, 0x00);
  codecWrite(0x00, 0x80); // power on, slave mode
  codecWrite(0x01, 0x3F); // all clocks on, MCLK from the MCLK pin
  codecWrite(0x02, 0x00); // MCLK 4.096 MHz: no pre-divide, no multiply
  codecWrite(0x03, 0x10); // ADC oversampling
  codecWrite(0x04, 0x20); // DAC oversampling
  codecWrite(0x05, 0x00); // ADC and DAC clock dividers = 1
  codecWrite(0x06, 0x03);
  codecWrite(0x07, 0x00);
  codecWrite(0x08, 0xFF);
  codecWrite(0x09, 0x0C); // serial in:  I2S, 16-bit
  codecWrite(0x0A, 0x0C); // serial out: I2S, 16-bit
  codecWrite(0x0D, 0x01); // analog power up
  codecWrite(0x0E, 0x02); // microphone amplifier and ADC on
  codecWrite(0x12, 0x00); // DAC power up
  codecWrite(0x13, 0x10); // output driver on
  codecWrite(0x1C, 0x6A); // ADC: no equaliser, remove DC offset
  codecWrite(0x37, 0x08);
  codecWrite(0x32, BOOT_VOLUME);
  if (mic) {
    codecWrite(0x17, 0xC8);     // ADC volume
    codecWrite(0x14, 0x1A);     // analog microphone input, amplifier at its top setting
    codecWrite(0x16, MIC_GAIN); // extra gain, 6 dB per step
  }
  return (uint16_t)(hi << 8 | lo);
}

// Plays the boot sound in the background, then switches the amplifier and codec off again.
void bootSoundTask(void *) {
  digitalWrite(AUDIO_PA, HIGH);
  delay(20);
  static int16_t chunk[256];
  const int16_t *pcm = (const int16_t *)bootPcm.data;
  uint32_t samples = bootPcm.len / 2;
  for (uint32_t i = 0; i < samples; i += 256) {
    uint32_t n = min((uint32_t)256, samples - i);
    memcpy(chunk, pcm + i, n * 2);
    i2s.write((uint8_t *)chunk, n * 2);
  }
  memset(chunk, 0, sizeof(chunk)); // a little silence so the tail is not cut off
  for (int k = 0; k < 6; k++) i2s.write((uint8_t *)chunk, sizeof(chunk));
  delay(60);
  digitalWrite(AUDIO_PA, LOW);
  i2s.end();
  digitalWrite(AUDIO_PWR, HIGH);
  audioBusy = false;
  vTaskDelete(NULL);
}

// ---- voice notes ----
// Hold BOOT on the home screen: the screen says "Recording" and the microphone records for as
// long as the button is held (VOICE_MAX_S at most). Letting go sends the recording to the
// server, which turns it into to-dos and notes and replies with a screen to show. Nothing is
// ever recorded without the button held and "Recording" on screen.
const uint32_t VOICE_MAX_BYTES = (uint32_t)VOICE_MAX_S * 16000 * 2;
uint8_t *voiceBuf = nullptr;    // a 44-byte WAV header, then the samples (in PSRAM)
volatile uint32_t voiceLen = 0; // bytes of samples recorded so far
volatile bool voiceStop = false, voiceDone = true;
volatile int voicePeak = 0;     // loudest sample, to judge the microphone gain

void voiceTask(void *) {
  static char skip[3200]; // the first 100 ms holds the thump of the codec switching on
  i2s.readBytes(skip, sizeof(skip));
  while (!voiceStop && voiceLen + 1024 <= VOICE_MAX_BYTES) {
    int16_t *s = (int16_t *)(voiceBuf + 44 + voiceLen);
    size_t n = i2s.readBytes((char *)s, 1024) & ~(size_t)1;
    for (size_t k = 0; k < n / 2; k++) {
      int a = abs(s[k]);
      if (a > voicePeak) voicePeak = a;
    }
    voiceLen += n;
    if (!n) delay(5);
  }
  voiceDone = true;
  vTaskDelete(NULL);
}

void wavHeader(uint8_t *h, uint32_t dataLen) {
  auto put32 = [&](int at, uint32_t v) { memcpy(h + at, &v, 4); };
  auto put16 = [&](int at, uint16_t v) { memcpy(h + at, &v, 2); };
  memcpy(h, "RIFF", 4);
  put32(4, 36 + dataLen);
  memcpy(h + 8, "WAVEfmt ", 8);
  put32(16, 16);
  put16(20, 1);      // PCM
  put16(22, 1);      // mono
  put32(24, 16000);  // samples per second
  put32(28, 32000);  // bytes per second
  put16(32, 2);
  put16(34, 16);
  memcpy(h + 36, "data", 4);
  put32(40, dataLen);
}

// Spoken replies: downloads the reply's clip (a 16 kHz 16-bit mono WAV, `len` bytes, made by
// the server with Piper) into the voice buffer, then plays it. A press of BOOT stops it.
void playReply(const char *id, uint32_t len) {
  if (!SPEAK_REPLIES || !id[0] || !voiceBuf || len <= 44 || len > 44 + VOICE_MAX_BYTES) return;
  unsigned long t0 = millis();
  uint32_t got = 0;
  HTTPClient http;
  http.setConnectTimeout(4000);
  httpBegin(http, String("/v1/say/") + id);
  http.addHeader("X-Device-Token", deviceToken);
  int code = http.GET();
  if (code == 200) {
    WiFiClient *s = http.getStreamPtr();
    while (got < len && millis() - t0 < 15000) {
      size_t avail = s->available();
      if (avail) got += s->readBytes(voiceBuf + got, min((uint32_t)avail, len - got));
      else if (!s->connected()) break;
      else delay(2);
    }
  }
  http.end();
  Serial.printf("GET /v1/say -> %d, %lu of %lu bytes in %lu ms\n", code, (unsigned long)got, (unsigned long)len, millis() - t0);
  if (got < len || memcmp(voiceBuf, "RIFF", 4) || memcmp(voiceBuf + 36, "data", 4)) return;
  uint32_t n;
  memcpy(&n, voiceBuf + 40, 4);
  n = min(n, got - 44) & ~(uint32_t)1;

  if (!audioBegin(false)) {
    i2s.end();
    digitalWrite(AUDIO_PWR, HIGH);
    Serial.println("Speech: the codec did not start");
    return;
  }
  codecWrite(0x32, SPEECH_VOLUME);
  digitalWrite(AUDIO_PA, HIGH);
  delay(20);
  uint32_t i = 0;
  bool stopped = false;
  for (; i < n; i += 1024) {
    if (digitalRead(BTN_BOOT) == LOW) { stopped = true; break; }
    i2s.write(voiceBuf + 44 + i, min((uint32_t)1024, n - i));
  }
  static int16_t silence[256] = {0}; // so the tail is not cut off
  for (int k = 0; k < 6; k++) i2s.write((uint8_t *)silence, sizeof(silence));
  delay(60);
  digitalWrite(AUDIO_PA, LOW);
  i2s.end();
  digitalWrite(AUDIO_PWR, HIGH);
  Serial.printf("Speech: played %lu of %lu ms%s\n", (unsigned long)(min(i, n) / 32), (unsigned long)(n / 32), stopped ? " (stopped by BOOT)" : "");
  if (stopped) while (digitalRead(BTN_BOOT) == LOW) delay(10); // that press only stops the speech
}

volatile bool uploadWarmDone = true;
void uploadWarmTask(void *) {
  unsigned long t0 = millis();
  bool ok = openUploadClient(5000);
  Serial.printf("Upload connection %s in %lu ms (opened while recording)\n", ok ? "open" : "FAILED", millis() - t0);
  uploadWarmDone = true;
  vTaskDelete(NULL);
}

void voiceEnd(const char *title, const char *why) {
  drawMessage(title, why);
  for (unsigned long t0 = millis(); millis() - t0 < 2500 || digitalRead(BTN_BOOT) == LOW;) delay(10);
  drawClock(true);
}

// Call with BOOT held down. Returns once the home screen is back.
void voiceNote() {
  for (unsigned long t0 = millis(); audioBusy && millis() - t0 < 5000;) delay(20); // let the boot sound finish
  if (audioBusy) return;
  if (!voiceBuf) voiceBuf = (uint8_t *)ps_malloc(44 + VOICE_MAX_BYTES);
  uint16_t chip = voiceBuf ? audioBegin(true) : 0;
  if (!chip) {
    i2s.end();
    digitalWrite(AUDIO_PWR, HIGH);
    Serial.printf("Voice: could not start (buffer %d, codec %x)\n", voiceBuf != nullptr, chip);
    voiceEnd("Voice", voiceBuf ? "The microphone did not start." : "Not enough memory to record.");
    return;
  }
  voiceLen = 0;
  voicePeak = 0;
  voiceStop = false;
  voiceDone = false;
  xTaskCreate(voiceTask, "voice", 4096, NULL, 2, NULL);
  // Open the upload connection while the user speaks, so a slow first contact overlaps the
  // recording instead of following it. Only when WiFi is already up (on USB it always is).
  uploadWarmDone = true;
  if (WiFi.status() == WL_CONNECTED) {
    uploadWarmDone = false;
    xTaskCreate(uploadWarmTask, "warm", 4096, NULL, 1, NULL);
  }
  drawMessage("Recording", "Speak now. Let go of the button to send.");
  while (digitalRead(BTN_BOOT) == LOW && !voiceDone) delay(10);
  voiceStop = true;
  while (!voiceDone) delay(5);
  for (unsigned long t0 = millis(); !uploadWarmDone && millis() - t0 < 6000;) delay(10);
  i2s.end();
  digitalWrite(AUDIO_PWR, HIGH);
  uint32_t ms = voiceLen / 32;
  int peak = voicePeak;
  Serial.printf("Voice: %lu ms recorded, peak %d of 32767\n", (unsigned long)ms, peak);
  if (ms < 600) {
    voiceEnd("Voice", "Too short. Keep holding the button while you speak.");
    return;
  }
  wavHeader(voiceBuf, voiceLen);
  drawMessage("Sending", String(ms / 1000.0f, 1) + " s recorded. Working on it...");

  int code = 0;
  String payload;
  if (connectWiFi()) {
    for (int attempt = 0; attempt < 4 && code <= 0; attempt++) { // the first request after a join can fail outright
      if (attempt) delay(300);
      HTTPClient http;
      http.setConnectTimeout(3000);
      unsigned long tc = millis();
      if (!httpBegin(http, "/v1/ask", true)) { // could not connect: one 3 s wait per attempt, not two
        code = -1;
        Serial.printf("POST /v1/ask -> no connection after %lu ms (attempt %d)\n", millis() - tc, attempt + 1);
        continue;
      }
      http.setReuse(false); // close after this request; the next voice note opens a fresh connection
      http.setTimeout(45000); // speech to text on the laptop takes a few seconds
      http.addHeader("X-Device-Token", deviceToken);
      http.addHeader("Content-Type", "audio/wav");
      http.addHeader("X-Voice", String(ms) + " ms, peak " + String(peak));
      unsigned long t0 = millis();
      code = http.POST(voiceBuf, 44 + voiceLen);
      payload = code == 200 ? http.getString() : "";
      http.end();
      Serial.printf("POST /v1/ask -> %d in %lu ms\n", code, millis() - t0);
    }
  }
  JsonDocument doc;
  if (code != 200 || deserializeJson(doc, payload)) {
    voiceEnd("Voice", code == 0 ? "No WiFi. The recording was not sent." : code < 0 ? "Could not reach the server. Not saved." : "The server could not handle it. Not saved.");
    return;
  }
  showBattery = false;
  drawScreen(doc["title"] | "Voice", doc["body"] | "", doc["items"].as<JsonArrayConst>());
  while (digitalRead(BTN_BOOT) == LOW) delay(10);
  playReply(doc["a"] | "", doc["al"] | 0);
  bool changed;
  fetchScreen(TODOS, changed); // a new to-do should be on the list when the user looks
  // The reply stays up for ten seconds after the speech, or until BOOT is pressed.
  while (digitalRead(BTN_BOOT) == LOW) delay(10);
  for (unsigned long t0 = millis(); millis() - t0 < 10000 && digitalRead(BTN_BOOT) == HIGH;) delay(10);
  while (digitalRead(BTN_BOOT) == LOW) delay(10);
  drawClock(true);
}

void setup() {
  // Latch battery power first, or the board dies the moment USB is unplugged.
  pinMode(VBAT_LATCH, OUTPUT);
  digitalWrite(VBAT_LATCH, HIGH);
  pinMode(AUDIO_PWR, OUTPUT);
  digitalWrite(AUDIO_PWR, HIGH); // audio off
  pinMode(EPD_PWR, OUTPUT);
  digitalWrite(EPD_PWR, LOW);    // panel on
  // After waking from deep sleep the pins are still held; release them now that they are set.
  gpio_deep_sleep_hold_dis();
  gpio_hold_dis((gpio_num_t)VBAT_LATCH);
  gpio_hold_dis((gpio_num_t)AUDIO_PWR);
  gpio_hold_dis((gpio_num_t)EPD_PWR);
  gpio_hold_dis((gpio_num_t)EPD_RST);
  gpio_hold_dis((gpio_num_t)EPD_CS);
  gpio_hold_dis((gpio_num_t)EPD_SCLK);
  gpio_hold_dis((gpio_num_t)EPD_MOSI);
  gpio_hold_dis((gpio_num_t)EPD_DC);
  gpio_hold_dis((gpio_num_t)AUDIO_PA);
  setenv("TZ", TZ_INFO, 1); // the time zone setting does not survive sleep; the time itself does
  tzset();
  esp_sleep_wakeup_cause_t wake = esp_sleep_get_wakeup_cause();
  bool fromNap = napping; // waking from a clock nap rather than a cold start or the sleep picture
  napping = false;
  rtc_gpio_deinit((gpio_num_t)BTN_PWR);
  rtc_gpio_deinit((gpio_num_t)BTN_BOOT);
  // Why this boot happened, sent to the server once for troubleshooting:
  // r = reset reason (1 power-on, 3 software, 8 deep-sleep wake, 9 brownout, 11 USB reset),
  // w = wake cause (2 PWR, 3 BOOT, 4 timer), p = learned PWR pressed level,
  // s = sleeps since power-on, n1 = woke from a clock nap.
  bootInfo = "r" + String((int)esp_reset_reason()) + " w" + String((int)wake) + " p" + String(pwrActive) +
             " s" + String(sleepCount) + (fromNap ? " n1" : "");
  pinMode(BTN_BOOT, INPUT_PULLUP);
  pinMode(BTN_PWR, INPUT_PULLUP);

  Serial.setTxBufferSize(4096); // room for a burst of log lines, since nothing waits for a reader
  Serial.begin(115200);
  // Never wait for a serial monitor. With the default timeout, log lines stall the whole
  // program once the USB buffer fills and nothing on the computer is reading it.
  Serial.setTxTimeoutMs(0);

  // A new version that keeps failing goes back to the previous one (see "updates").
  updateBootCheck(esp_reset_reason() != ESP_RST_DEEPSLEEP);
  loadSettings();
  setupAssets(!fromNap); // a cold boot also checks LittleFS has the pictures and sound
  bootInfo += " v" + String(FW_VERSION);

  // Minute tick of the clock: redraw and go straight back to sleep. No sound, no WiFi.
  if (fromNap && wake == ESP_SLEEP_WAKEUP_TIMER) clockTick();

  // Drain over the sleep that just ended: z<kind> <minutes>m <mV before>><mV now>
  // (kind 1 = sleep picture, 2 = clock naps).
  if (sleepKind) {
    bootInfo += " z" + String(sleepKind) + " " + String((long)((time(nullptr) - sleepAt) / 60)) + "m " +
                String(sleepMv) + ">" + String(batteryMv());
    sleepKind = 0;
  }

  // Start the boot sound first so it plays while the screen and WiFi come up. Not after a
  // clock nap: the clock looked awake, so a button press there is not a "boot".
  // a = codec chip ID as read over I2C (8311 expected, 0 = codec did not answer).
  if (!fromNap && asset(bootPcm).data) {
    uint16_t chip = audioBegin(false);
    bootInfo += " a" + String(chip, HEX);
    audioBusy = chip != 0;
    if (chip) xTaskCreate(bootSoundTask, "bootsound", 4096, NULL, 1, NULL);
    else digitalWrite(AUDIO_PWR, HIGH);
  }

  if (!fromNap) delay(1500); // give USB serial time to attach so early logs are visible
  Serial.println("\nWEBNOTE boot");
  Serial.printf("PSRAM: %u bytes\n", ESP.getPsramSize());

  SPI.begin(EPD_SCLK, -1, EPD_MOSI, EPD_CS);
  display.init(0, true, 2, false);
  display.setRotation(0);
  display.setTextWrap(false);
  Serial.println("Display ready");

  if (fromNap && wake == ESP_SLEEP_WAKEUP_EXT0) {
    // PWR on the clock face means "sleep". Wait for the button to be let go first, or the
    // press that is still held would wake the board again at once.
    int active = pwrActive >= 0 ? pwrActive : 0;
    for (unsigned long t0 = millis(); digitalRead(BTN_PWR) == active && millis() - t0 < 3000;) delay(10);
    goToSleep(active);
  }
  // BOOT on the clock: next screen. On the night face it shows the clock, with the time.
  // If BOOT is still held a moment later, it is a voice note instead.
  bool talk = false;
  if (fromNap && wake == ESP_SLEEP_WAKEUP_EXT1) {
    if (!nightShown) {
      while (digitalRead(BTN_BOOT) == LOW && millis() < LONG_PRESS_MS) delay(10);
      talk = digitalRead(BTN_BOOT) == LOW;
    }
    current = (nightShown || talk) ? CLOCK : TODOS;
  }

  // Screens remembered through sleep (empty after a power-off or a restart).
  for (int i = TODOS; i < NUM_SCREENS; i++)
    if (rtcCache[i - TODOS][0]) cacheRaw[i] = rtcCache[i - TODOS];

  // Show something useful at once if we can: the clock if the time survived the sleep, or a
  // remembered screen. The fetch below then redraws only what changed.
  if (talk) voiceNote();
  bool shown = talk || ((current == CLOCK ? timeValid() : cacheRaw[current].length() > 0) && drawCached(current));
  if (!shown) drawMessage("WEBNOTE", "Syncing...");
  // The press that woke the board may still be held; do not count it as a second press.
  for (unsigned long t0 = millis(); digitalRead(BTN_BOOT) == LOW && millis() - t0 < 3000;) delay(10);
  busyPoll = true;
  refreshAll(!shown);
  lastActivity = millis(); // count idle time from when the first screen is up
}

void loop() {
  keepAlive();
  if (digitalRead(BTN_BOOT) == LOW) {
    delay(30); // debounce
    if (digitalRead(BTN_BOOT) == LOW) {
      lastActivity = millis();
      // On the home screen, holding BOOT records a voice note for as long as it is held.
      if (current == CLOCK) {
        unsigned long t0 = millis();
        while (digitalRead(BTN_BOOT) == LOW && millis() - t0 < LONG_PRESS_MS) delay(10);
        if (digitalRead(BTN_BOOT) == LOW) {
          voiceNote();
          lastActivity = millis();
          return;
        }
      }
      // The to-do screen also uses a long press: the first one brings up a cursor on the top
      // to-do of the page, then a short press moves it down (on to the next page, and past the
      // last to-do it goes away) and a long press marks that to-do done or open again. Without
      // the cursor, a short press shows the next page of to-dos, then the next screen. On the habits screen a long press ticks or unticks
      // today for the habit shown, and a short press goes to the next habit's month.
      int none = -1;
      int *sel = current == TODOS ? &todoSel : &none;
      int count = current == HABITS ? habitN : current == TODOS ? todoN : 0;
      bool longPress = false;
      if (count > 0) {
        unsigned long t0 = millis();
        while (digitalRead(BTN_BOOT) == LOW && millis() - t0 < LONG_PRESS_MS) delay(10);
        longPress = digitalRead(BTN_BOOT) == LOW;
        Serial.printf("Button: %s press after %lu ms, screen %d, cursor %d of %d\n", longPress ? "long" : "short",
                      millis() - t0, current, *sel, count);
      }
      if (longPress) {
        if (current == HABITS) {
          toggleHabit(habitPage);
        } else if (*sel < 0) {
          *sel = todoStart[todoPage];
          drawCached(current);
        } else {
          completeTodo(todoSel);
        }
        while (digitalRead(BTN_BOOT) == LOW) delay(10);
      } else if (current == TODOS && count > 0 && *sel >= 0) {
        *sel = *sel + 1 < count ? *sel + 1 : -1;
        drawCached(current);
      } else if (current == TODOS && todoPage + 1 < todoPages) {
        todoPage++;
        drawCached(TODOS);
        while (digitalRead(BTN_BOOT) == LOW) delay(10);
      } else if (current == HABITS && habitPage + 1 < habitN) {
        habitPage++;
        drawCached(HABITS);
      } else {
        habitPage = 0;
        todoPage = 0;
        // Next screen. Act on press, not release, and draw from the cache before touching the network.
        current = (current + 1) % NUM_SCREENS;
        Serial.printf("Button: screen %d\n", current);
        bool shown = drawCached(current);
        while (digitalRead(BTN_BOOT) == LOW) delay(10);
        if (current != CLOCK && (!shown || millis() - cacheAt[current] > FRESH_MS)) refreshScreen(current, !shown);
      }
      lastActivity = millis();
    }
  }
  if (todoSel >= 0 && (current != TODOS || millis() - lastActivity > HABIT_SELECT_MS)) {
    todoSel = -1;
    if (current == TODOS) drawCached(TODOS);
  }
  checkPwrButton();
  // Auto sleep after idle (an error screen sleeps too, rather than draining the battery). Skipped while plugged into a computer (USB data present), so the
  // board stays reachable for flashing; a plain charger or battery power does not count.
  // On battery (or a charger) the board does not stay awake: any other screen returns to the
  // clock after IDLE_SLEEP_MS, and the clock naps between minutes after CLOCK_NAP_MS. If the
  // time was never set (no WiFi since power-on) there is no clock to show, so it sleeps fully.
  // Minute tick while awake; also redraws when the next-event line changes.
  if (current == CLOCK && (clockStamp() != clockShown || strcmp(nextEvent(), clockEv))) drawClock(false);
  unsigned long idle = millis() - lastActivity;
  if (idle > (current == CLOCK ? CLOCK_NAP_MS : IDLE_SLEEP_MS) && !usbHostPresent()) {
    if (timeValid()) {
      if (current != CLOCK) {
        current = CLOCK;
        drawClock(false);
      }
      Serial.println("Idle: clock nap");
      clockNap();
    } else if (idle > IDLE_SLEEP_MS) {
      Serial.println("Idle: sleeping");
      // If PWR was never pressed its polarity is unknown; it is idle now, so pressed is the opposite.
      goToSleep(pwrActive >= 0 ? pwrActive : !digitalRead(BTN_PWR));
    }
  }
  // An error screen is showing (nothing cached for this screen): keep trying every 5 s.
  static unsigned long lastRetry = 0;
  if (current != CLOCK && !cacheRaw[current].length() && millis() - lastRetry > 5000) {
    refreshScreen(current, true);
    lastRetry = millis();
  }
  if (millis() - lastFetch > REFRESH_MS) refreshAll(false);
  delay(5);
}
