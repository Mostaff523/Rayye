// Host-side protocol test: g++ -std=c++17 -Wall -Istubs -I../rayye_mega -x c++ test_protocol.cpp -o test_protocol && ./test_protocol
#include "../rayye_mega/rayye_mega.ino"
#include <cassert>
#include <iostream>
uint8_t MCUSR=1; unsigned long fakeMillis=0; std::map<int,int> pinLevel; FakeSerial Serial;
std::string send(const std::string&l){Serial.out.clear();for(char c:l+"\n")Serial.in.push_back(c);loop();return Serial.out;}
#define EXPECT(cond) do{ if(!(cond)){std::cerr<<"FAIL line "<<__LINE__<<"\n"; return 1;} }while(0)
int main(){
  captureResetFlags(); setup();
  std::cout<<Serial.out;
  EXPECT(Serial.out=="EVT BOOT POWERON 0.1.0\n");
  for(int p=22;p<=28;p++) EXPECT(pinLevel[p]==HIGH); // active-LOW: OFF = HIGH
  EXPECT(send("PING a1")=="ACK a1 PONG\n");
  EXPECT(send("SET a2 SV1 1")=="ACK a2 SV1=1\n");
  EXPECT(pinLevel[22]==LOW && pinLevel[28]==LOW);    // valve ON, master ON
  EXPECT(send("SET a3 sv9 1")=="NAK a3 BADOUT\n");
  EXPECT(send("SET a4 SV1 2")=="NAK a4 BADVAL\n");
  EXPECT(send("SET a5 SV1")=="NAK a5 BADARGS\n");
  EXPECT(send("FOO a6")=="NAK a6 BADCMD\n");
  EXPECT(send("PING")=="NAK - BADID\n");
  EXPECT(send(std::string(80,'x'))=="NAK - TOOLONG\n");
  EXPECT(send("")=="");
  std::cout<<send("STATUS s1");
  EXPECT(send("SET a7 SV1 0")=="ACK a7 SV1=0\n");
  EXPECT(pinLevel[22]==HIGH && pinLevel[28]==HIGH);  // master drops with last output
  // watchdog
  send("SET b1 P1 1"); EXPECT(pinLevel[26]==LOW);
  fakeMillis+=3001; std::string o=send(""); std::cout<<o;
  EXPECT(o=="EVT WATCHDOG ALLOFF\n"); EXPECT(pinLevel[26]==HIGH && pinLevel[28]==HIGH);
  EXPECT(linkState==LINK_LOST);
  EXPECT(send("PING c1")=="ACK c1 PONG\n");
  // max on-time
  send("SET d1 SV2 1"); for(int k=0;k<1900;k++){fakeMillis+=1000; send("PING p"+std::to_string(k%9));}
  EXPECT(pinLevel[23]==HIGH);
  std::cout<<send("STATUS s3")<<send("VERSION v1")<<"ALL PASS\n";
}
