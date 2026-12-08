// Pins for the Waveshare ESP32-S3-ePaper-1.54 V2.
// Checked against Waveshare's user_config.h and board_power_bsp.cpp (ESP-IDF/V2/09_LVGL_V8_Test).
#pragma once

// E-paper (SSD1681, 200 x 200). BUSY is HIGH while the panel is busy.
#define EPD_SCLK 12
#define EPD_MOSI 13
#define EPD_CS   11
#define EPD_DC   10
#define EPD_RST  9
#define EPD_BUSY 8
#define EPD_PWR  6    // active LOW: drive 0 to power the panel

#define VBAT_LATCH 17 // HIGH keeps the board on when running from battery
#define AUDIO_PWR  42 // active LOW: drive 0 to power the audio circuit

// Audio: one ES8311 codec on I2C (SDA/SCL below) and I2S. Pins from Waveshare's
// 08_Audio_Test board_cfg.txt (board "S3_ePaper_1_54").
#define I2S_MCLK 14
#define I2S_BCLK 15
#define I2S_WS   38
#define I2S_DOUT 45   // ESP32 -> codec (speaker)
#define I2S_DIN  16   // codec -> ESP32 (microphone)
#define AUDIO_PA 46   // speaker amplifier enable, HIGH = on (confirmed: the boot sound plays)
#define ES8311_ADDR 0x18 // the codec's usual address; confirmed at boot by reading its chip ID
// Codec DAC volume, 0x00 (mute) to 0xFF, 0.5 dB per step; 0xBF is 0 dB (full, loud).
// 0x89 is -27 dB, which sounds about 15 % as loud as full. Roughly 20 steps (0x14) down
// halves the loudness again; 20 up doubles it.
#define BOOT_VOLUME 0x89
// Spoken replies: 1 = after a voice note, play the server's spoken answer; 0 = screen only.
// SPEECH_VOLUME uses the same scale as BOOT_VOLUME. 0x9D is 10 dB above the boot sound
// (about twice as loud), a first guess for a voice: tune it by ear.
#define SPEAK_REPLIES 1
#define SPEECH_VOLUME 0x9D
// Voice notes: longest recording, and the microphone's extra gain (0-7, 6 dB per step).
// The server log shows each recording's peak level out of 32767: raise the gain if peaks
// stay under about 3000 for normal speech, lower it if they sit at 32767 (clipping).
#define VOICE_MAX_S 30
#define MIC_GAIN 4

#define BTN_BOOT 0    // active LOW with pull-up. TALK later; switches screens for now
#define BTN_PWR  18   // active LOW (confirmed on the device 2026-12-02). Sleep / wake

// Battery sense. NOT verified against the schematic: GPIO4 (ADC1 channel 3) through an
// assumed 2:1 divider. The firmware reports the raw reading to the server log to check it.
#define BAT_ADC     4
#define BAT_DIVIDER 2.0f

#define I2C_SDA 47
#define I2C_SCL 48

// Set to 1 to try the phone hotspot (WIFI_SSID2 in secrets.h) before the home network.
// Only for testing the hotspot at home; leave at 0.
#define WIFI_PREFER_HOTSPOT 0
// While WiFi is up, send a tiny packet to the server this often so the router keeps the board
// reachable (it went unreachable for ~15 s after quiet spells). 0 turns it off.
#define KEEPALIVE_MS 3000UL

// Clock. Time zone in POSIX form; this one is US Pacific with daylight saving.
#define TZ_INFO "PST8PDT,M3.2.0,M11.1.0"
#define CLOCK_NAP_MS (15UL * 1000UL)     // on the clock, start napping between minutes this long after the last press
#define TIME_RESYNC_S (3L * 3600L)       // while napping, join WiFi this often to correct the time and fetch calendar events
// Night mode, on battery only: between these hours (24-hour clock) the minute updates stop
// and a night face is shown. BOOT still shows the time. Set both the same to switch it off.
#define NIGHT_START_H 0
#define NIGHT_END_H   7

#define IDLE_SLEEP_MS (60UL * 1000UL)    // other screens return to the clock this long after the last press (not while on a computer's USB)
#define REFRESH_MS (5UL * 60UL * 1000UL) // re-fetch the current screen this often
