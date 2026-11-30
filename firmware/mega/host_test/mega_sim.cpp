// Mega simulator: the real rayye_mega firmware with stubbed pins, a real-time
// clock, and the serial port on stdin/stdout. Lets edge/ code and
// tools/bench_test.py run against the actual protocol logic with no board.
//
//   g++ -std=c++17 -Wall -Istubs -I../rayye_mega -x c++ mega_sim.cpp -o mega_sim -static
//   ./mega_sim            (type: PING a1 / SET a2 SV1 1 / STATUS a3 ...)
//
// From Python: subprocess.Popen(["./mega_sim"], stdin=PIPE, stdout=PIPE) and
// read/write lines exactly as over the USB port. Silent for > 3 s -> EVT WATCHDOG.
#include "../rayye_mega/rayye_mega.ino"
#include <chrono>
#include <cstdio>
#include <mutex>
#include <thread>

uint8_t MCUSR = 1;                     // report POWERON
unsigned long fakeMillis = 0;
std::map<int, int> pinLevel;
FakeSerial Serial;

static std::mutex inputLock;
static std::deque<char> input;         // filled by the stdin thread

int main() {
  auto start = std::chrono::steady_clock::now();
  auto nowMs = [&] {
    return (unsigned long)std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - start).count();
  };

  // stdin blocks, so read it on its own thread.
  std::thread([] {
    int c;
    while ((c = std::getchar()) != EOF) {
      std::lock_guard<std::mutex> g(inputLock);
      input.push_back((char)c);
    }
    std::exit(0);                      // stdin closed: the "Pi" went away
  }).detach();

  captureResetFlags();
  setup();
  for (;;) {
    // Real time, but never backwards (the stubbed delay() also advances it).
    if (nowMs() > fakeMillis) fakeMillis = nowMs();
    {
      std::lock_guard<std::mutex> g(inputLock);
      while (!input.empty()) { Serial.in.push_back(input.front()); input.pop_front(); }
    }
    loop();
    if (!Serial.out.empty()) {
      std::fwrite(Serial.out.data(), 1, Serial.out.size(), stdout);
      std::fflush(stdout);
      Serial.out.clear();
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
  }
}
