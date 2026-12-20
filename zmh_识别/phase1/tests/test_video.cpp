#include "phase1/tracker.hpp"
#include <opencv2/videoio.hpp>
#include <sstream>
#include <vector>
#include <fstream>
#include <iostream>
#include <stdexcept>
namespace fs=std::filesystem;
using namespace cv;
using std::string;

void testVideo() {
    fs::create_directories(projectRoot()/"runs");
    string path=(projectRoot()/"runs"/u8"商品测试.avi").u8string();
    VideoWriter video(path,VideoWriter::fourcc('M','J','P','G'),20,Size(640,360));
    if (!video.isOpened()) throw std::runtime_error("MJPG unavailable");
    for (int i=0;i<30;++i) video.write(synthetic(i,i<18));
    video.release();
    std::ifstream csv(run({path,Rect(100,100,100,140),.6,true})/"frames.csv");
    string line;
    std::getline(csv,line);
    int n=0;
    while (std::getline(csv,line)) {
        std::istringstream row(line + ",end");
        std::vector<string> fields;
        string value;
        while (std::getline(row,value,',')) fields.push_back(value);
        if (fields.size()!=16 ||
            (n==16 && fields[5]!="candidate") ||
            (n==29 && (fields[5]!="review" || !fields[11].empty())))
            throw std::runtime_error("Unexpected CSV: "+line);
        ++n;
    }
    if (n!=30) throw std::runtime_error("Expected 30 frames");
}

int main() try {
    testVideo();
    return 0;
} catch (const std::exception& e) {
    std::cerr<<e.what()<<'\n';
    return 1;
}
