// Host-side protocol test for rayye_mega (no board needed).
// Checks the firmware against docs/SERIAL_PROTOCOL.md using stubbed Arduino calls.
//
//   g++ -std=c++17 -Wall -Istubs -I../rayye_mega -x c++ test_protocol.cpp -o test_protocol
//   ./test_protocol
#include "../rayye_mega/rayye_mega.ino"
#include <iostream>

uint8_t MCUSR = 1;                     // PORF: power-on reset
unsigned long fakeMillis = 0;
std::map<int, int> pinLevel;
FakeSerial Serial;

static int failures = 0;
static int checks = 0;

// Feed one line to the Mega, run one loop(), return everything it printed.
std::string send(const std::string &line) {
  Serial.out.clear();
  for (char c : line + "\n") Serial.in.push_back(c);
  loop();
  return Serial.out;
}
// Run one loop() with no input (time passing).
std::string tick() { Serial.out.clear(); loop(); return Serial.out; }

#define CHECK(name, cond) do { checks++; if (!(cond)) { failures++; \
  std::cerr << "FAIL  " << name << "  (line " << __LINE__ << ")\n"; } } while (0)
#define CHECK_EQ(name, got, want) do { checks++; std::string g_ = (got), w_ = (want); \
  if (g_ != w_) { failures++; std::cerr << "FAIL  " << name << "  (line " << __LINE__ << ")\n" \
  << "      got:  " << g_ << "      want: " << w_; } } while (0)

// active-LOW (config.h default): ON = LOW, OFF = HIGH
bool on(int pin)  { return pinLevel[pin] == LOW; }
bool off(int pin) { return pinLevel[pin] == HIGH; }
const int SV1 = 22, SV2 = 23, SV3 = 24, P1 = 26, P2 = 27, MASTER = 28;

bool stopping1(const std::string &id) {
  return send("STATUS " + id).find(" STOPPING=1 ") != std::string::npos;
}

// PING once a second until an EVT appears (max n seconds); return the EVT lines.
std::string pingUntilEvent(int seconds) {
  std::string events;
  for (int k = 0; k < seconds; k++) {
    fakeMillis += 1000;
    std::string out = send("PING k");
    for (size_t a = 0, b; (b = out.find('\n', a)) != std::string::npos; a = b + 1)
      if (out.compare(a, 3, "EVT") == 0) events += out.substr(a, b - a + 1);
    if (!events.empty()) break;
  }
  return events;
}

// STATUS minus the UP= field, which depends on time.
std::string statusNoUp(const std::string &id) {
  std::string s = send("STATUS " + id);
  size_t p = s.find(" UP=");
  return p == std::string::npos ? s : s.substr(0, p) + "\n";
}

int main() {
  // --- boot -----------------------------------------------------------------
  captureResetFlags();
  setup();
  CHECK_EQ("boot event", Serial.out, "EVT BOOT POWERON FW=0.3.0 PROTO=2\n");
  bool allOffAtBoot = true;
  for (int p = 22; p <= 28; p++) allOffAtBoot &= off(p);
  CHECK("all outputs + master OFF at boot", allOffAtBoot);
  CHECK("link waits for first command", linkState == LINK_WAIT);
  fakeMillis += 10000;
  CHECK_EQ("no watchdog before first command", tick(), "");

  // --- handshake ------------------------------------------------------------
  CHECK_EQ("VERSION", send("VERSION v1"),
           "ACK v1 FW=0.3.0 PROTO=2 RELAY6=ACTIVE_LOW MASTER=ACTIVE_LOW "
           "OUTPUTS=SV1,SV2,SV3,SV4,P1,P2\n");
  CHECK_EQ("PING", send("PING a1"), "ACK a1 PONG\n");
  CHECK_EQ("STATUS idle", statusNoUp("s1"),
           "ACK s1 SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=0 MAXON=- STOPPING=0 FLOW=0\n");

  // --- SET and the master relay ---------------------------------------------
  CHECK_EQ("SET SV1 1", send("SET a2 SV1 1"), "ACK a2 SV1=1\n");
  CHECK("SV1 and master ON", on(SV1) && on(MASTER));
  CHECK_EQ("SET is idempotent", send("SET a3 SV1 1"), "ACK a3 SV1=1\n");
  CHECK_EQ("lower-case command/output", send("set a4 p1 1"), "ACK a4 P1=1\n");
  CHECK_EQ("SET SV1 0", send("SET a5 SV1 0"), "ACK a5 SV1=0\n");
  CHECK("master stays ON while P1 is ON", off(SV1) && on(P1) && on(MASTER));
  CHECK_EQ("SET P1 0", send("SET a6 P1 0"), "ACK a6 P1=0\n");
  CHECK("master drops with the last output", off(P1) && off(MASTER));
  CHECK_EQ("CRLF line ending", send("PING a7\r"), "ACK a7 PONG\n");
  CHECK_EQ("ALLOFF", send("ALLOFF a8"), "ACK a8 ALLOFF\n");

  // --- errors -----------------------------------------------------------------
  CHECK_EQ("unknown output", send("SET e1 SV9 1"), "NAK e1 BADOUT\n");
  CHECK_EQ("MASTER is not settable", send("SET e2 MASTER 1"), "NAK e2 BADOUT\n");
  CHECK_EQ("bad value", send("SET e3 SV1 2"), "NAK e3 BADVAL\n");
  CHECK_EQ("missing value", send("SET e4 SV1"), "NAK e4 BADARGS\n");
  CHECK_EQ("extra SET arg", send("SET e5 SV1 1 x"), "NAK e5 BADARGS\n");
  CHECK("rejected SET leaves SV1 OFF", off(SV1));
  CHECK_EQ("extra PING arg", send("PING e6 x"), "NAK e6 BADARGS\n");
  CHECK_EQ("unknown command", send("FOO e7"), "NAK e7 BADCMD\n");
  CHECK_EQ("missing id", send("PING"), "NAK - BADID\n");
  CHECK_EQ("id with bad char", send("PING a.b"), "NAK - BADID\n");
  CHECK_EQ("16-char id ok", send("PING abcdefghijklmnop"), "ACK abcdefghijklmnop PONG\n");
  CHECK_EQ("17-char id", send("PING abcdefghijklmnopq"), "NAK - BADID\n");
  CHECK_EQ("64-char line ok", send("PING z" + std::string(57, ' ') + " "), "ACK z PONG\n");
  CHECK_EQ("65-char line", send(std::string(65, 'x')), "NAK - TOOLONG\n");
  CHECK_EQ("blank line ignored", send(""), "");

  // --- link watchdog ----------------------------------------------------------
  send("SET w1 P1 1");                          // includes the 50 ms master settle
  fakeMillis = lastValidCmdMs + 3000;
  CHECK_EQ("no trip at exactly 3000 ms", tick(), "");
  fakeMillis += 1;
  CHECK_EQ("trip after 3000 ms", tick(), "EVT WATCHDOG ALLOFF\n");
  CHECK("trip: P1 and master OFF", off(P1) && off(MASTER));
  fakeMillis += 5000;
  CHECK_EQ("trip reported once", tick(), "");
  CHECK_EQ("TRIPS counts the trip", statusNoUp("w2"),
           "ACK w2 SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=1 MAXON=- STOPPING=0 FLOW=0\n");
  CHECK("link OK again after a command", linkState == LINK_OK);

  send("SET w3 SV1 1");
  fakeMillis += 2000;
  send("SET w4 SV9 1");                         // NAK: must not feed the watchdog
  fakeMillis += 1001;
  CHECK_EQ("NAKs do not feed the watchdog", tick(), "EVT WATCHDOG ALLOFF\n");
  CHECK("SV1 OFF after second trip", off(SV1));

  // --- max-ON cap + latch -----------------------------------------------------
  // The Pi re-sends SET SV2 1 every second (a reconcile loop). Re-sending must
  // not restart the 30 min timer, and after the cap it must be refused.
  std::string events, lastReply;
  CHECK_EQ("SET SV2 1", send("SET m0 SV2 1"), "ACK m0 SV2=1\n");
  for (int k = 1; k <= 1805; k++) {
    fakeMillis += 1000;
    std::string out = send("SET m" + std::to_string(k) + " SV2 1");
    for (size_t a = 0, b; (b = out.find('\n', a)) != std::string::npos; a = b + 1) {
      std::string l = out.substr(a, b - a + 1);   // reply and events can share a loop()
      if (l.rfind("EVT", 0) == 0) events += l; else lastReply = l;
    }
  }
  CHECK_EQ("cap fires once", events, "EVT MAXON SV2\n");
  CHECK("SV2 OFF after cap", off(SV2) && off(MASTER));
  CHECK_EQ("SET 1 refused while latched", lastReply, "NAK m1805 MAXON\n");
  CHECK_EQ("STATUS shows latch", statusNoUp("m2"),
           "ACK m2 SV1=0 SV2=0 SV3=0 SV4=0 P1=0 P2=0 MASTER=0 TRIPS=2 MAXON=SV2 STOPPING=0 FLOW=0\n");
  CHECK_EQ("other outputs unaffected", send("SET m3 SV3 1"), "ACK m3 SV3=1\n");
  send("SET m4 SV3 0");
  CHECK_EQ("SET 0 clears the latch", send("SET m5 SV2 0"), "ACK m5 SV2=0\n");
  CHECK_EQ("SET 1 accepted after clear", send("SET m6 SV2 1"), "ACK m6 SV2=1\n");
  // Latch again, then clear with ALLOFF.
  for (int k = 0; k < 1801; k++) { fakeMillis += 1000; send("PING q"); }
  CHECK_EQ("latched again", send("SET m7 SV2 1"), "NAK m7 MAXON\n");
  send("ALLOFF m8");
  CHECK_EQ("ALLOFF clears the latch", send("SET m9 SV2 1"), "ACK m9 SV2=1\n");
  send("ALLOFF m10");

  // --- safe shutdown order: pumps OFF, wait 1 s, valves OFF, master OFF -----
  send("SET o1 SV1 1"); send("SET o2 SV3 1"); send("SET o3 P1 1"); send("SET o4 P2 1");
  CHECK_EQ("ALLOFF is ACKed at once", send("ALLOFF o5"), "ACK o5 ALLOFF\n");
  CHECK("ALLOFF: P1 and P2 OFF first", off(P1) && off(P2));
  CHECK("ALLOFF: valves and master still ON", on(SV1) && on(SV3) && on(MASTER));
  CHECK("STATUS shows STOPPING=1", stopping1("o6"));
  CHECK_EQ("SET 1 refused while stopping", send("SET o7 P1 1"), "NAK o7 BUSY\n");
  CHECK("refused SET left P1 OFF", off(P1));
  fakeMillis += 999; tick();
  CHECK("valves still open at 999 ms", on(SV1) && on(SV3) && on(MASTER));
  fakeMillis += 1; tick();
  CHECK("valves + master OFF at 1000 ms", off(SV1) && off(SV3) && off(MASTER));
  CHECK("STOPPING=0 when done", !stopping1("o8"));
  CHECK_EQ("SET accepted after shutdown", send("SET o9 SV1 1"), "ACK o9 SV1=1\n");

  // No pump ran in the last second -> nothing to wait for.
  CHECK_EQ("ALLOFF with valves only", send("ALLOFF o10"), "ACK o10 ALLOFF\n");
  CHECK("valves-only ALLOFF closes at once", off(SV1) && off(MASTER) && !stopping1("o11"));

  // The Pi stopped P1 400 ms before ALLOFF: valves wait the remaining 600 ms.
  send("SET r1 SV2 1"); send("SET r2 P1 1"); send("SET r3 P1 0");
  fakeMillis += 400;
  send("ALLOFF r4");
  fakeMillis += 599; tick();
  CHECK("run-down counts from the pump stop", on(SV2));
  fakeMillis += 1; tick();
  CHECK("valve closes 1 s after the pump stop", off(SV2) && off(MASTER));

  // SET x 0 is still accepted while stopping (closing early is safe: pumps are OFF).
  send("SET r5 SV1 1"); send("SET r6 P2 1"); send("ALLOFF r7");
  CHECK_EQ("SET 0 accepted while stopping", send("SET r8 SV1 0"), "ACK r8 SV1=0\n");
  CHECK("closing the last valve drops the master", off(SV1) && off(MASTER));
  fakeMillis += 1000; tick();
  CHECK("stopping ends", !stopping1("r9"));

  // Link watchdog: same order.
  send("SET g1 SV1 1"); send("SET g2 P2 1");
  fakeMillis = lastValidCmdMs + 3001;
  CHECK_EQ("watchdog trip", tick(), "EVT WATCHDOG ALLOFF\n");
  CHECK("watchdog: P2 OFF first", off(P2) && on(SV1) && on(MASTER));
  fakeMillis += 1000; tick();
  CHECK("watchdog: valve + master OFF 1 s later", off(SV1) && off(MASTER));

  // Max-ON on a valve while a pump runs: whole system shuts down in order,
  // only the capped valve is latched.
  send("SET h1 SV2 1");
  fakeMillis += 1000;
  send("SET h2 SV3 1"); send("SET h3 P1 1");
  CHECK_EQ("cap on SV2 reported once", pingUntilEvent(1900), "EVT MAXON SV2\n");
  CHECK("max-ON: P1 OFF first", off(P1) && on(SV2) && on(SV3) && on(MASTER));
  fakeMillis += 1000; tick();
  CHECK("max-ON: valves + master OFF 1 s later", off(SV2) && off(SV3) && off(MASTER));
  CHECK("only SV2 latched", send("STATUS h4").find(" MAXON=SV2 ") != std::string::npos);
  CHECK_EQ("P1 not latched", send("SET h5 P1 1"), "ACK h5 P1=1\n");
  CHECK_EQ("SV2 still latched", send("SET h6 SV2 1"), "NAK h6 MAXON\n");

  // Max-ON on a pump: pump OFF at once, valve 1 s later.
  send("ALLOFF h7");
  send("SET i1 P2 1"); fakeMillis += 1000; send("SET i2 SV4 1");
  CHECK_EQ("cap on P2 reported once", pingUntilEvent(1900), "EVT MAXON P2\n");
  CHECK("pump cap: P2 OFF at once, valve still ON", off(P2) && on(25) && on(MASTER));
  fakeMillis += 1000; tick();
  CHECK("pump cap: valve + master OFF 1 s later", off(25) && off(MASTER));
  send("ALLOFF i3");

  // --- flow meter ---------------------------------------------------------------
  onFlowPulse(); onFlowPulse(); onFlowPulse();
  CHECK("FLOW counts pulses", send("STATUS f1").find(" FLOW=3 ") != std::string::npos);

  std::cout << checks - failures << "/" << checks << " checks passed\n";
  if (failures) { std::cout << "FAILED\n"; return 1; }
  std::cout << "ALL PASS\n";
  return 0;
}
