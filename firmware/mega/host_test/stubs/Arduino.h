#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <strings.h>
#include <ctype.h>
#include <string>
#include <deque>
#include <map>
#include <utility>
#include <vector>
#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define FALLING 2
#define LED_BUILTIN 13
#define F(x) (x)
#define _BV(b) (1<<(b))
#define WDRF 3
#define BORF 2
#define EXTRF 1
#define PORF 0
extern uint8_t MCUSR;
extern unsigned long fakeMillis;
extern std::map<int,int> pinLevel;
inline unsigned long millis(){return fakeMillis;}
inline void delay(unsigned long ms){fakeMillis+=ms;}
inline std::vector<std::pair<int,int>> pinWrites;   // relay pins only, in order (tests check the switching order)
inline void digitalWrite(int p,int v){pinLevel[p]=v; if(p!=LED_BUILTIN) pinWrites.push_back({p,v});}
inline void pinMode(int,int){}
inline int digitalPinToInterrupt(int p){return p;}
inline void attachInterrupt(int,void(*)(),int){}
inline void noInterrupts(){} inline void interrupts(){}
struct FakeSerial {
  std::deque<char> in; std::string out;
  void begin(unsigned long){}
  int available(){return in.size();}
  int read(){char c=in.front();in.pop_front();return c;}
  void print(const char*s){out+=s;} void print(char c){out+=c;}
  void print(unsigned long v){out+=std::to_string(v);} void print(unsigned int v){out+=std::to_string(v);}
  void println(const char*s){out+=s;out+="\n";} void println(char c){out+=c;out+="\n";} void println(){out+="\n";}
};
extern FakeSerial Serial;
