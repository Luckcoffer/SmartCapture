#include "phase1/recorder.hpp"
#include "phase1/tracker.hpp"
#include <opencv2/imgproc.hpp>
#include <chrono>
#include <iostream>
#include <stdexcept>

namespace fs=std::filesystem;

static void verify(const fs::path& path, int expected, bool marked) {
    cv::VideoCapture input(path.u8string());
    if (!input.isOpened() || std::abs(input.get(cv::CAP_PROP_FPS)-20)>0.01)
        throw std::runtime_error("Cannot read recording at 20 fps");
    cv::Mat image;
    int n=0;
    while (input.read(image)) {
        const auto green=cv::mean(image(cv::Rect(20,20,32,32)))[1];
        if (image.size()!=cv::Size(640,360) || (green>160)!=marked)
            throw std::runtime_error("Unexpected overlay in "+path.u8string());
        ++n;
    }
    if (n!=expected) throw std::runtime_error("Unexpected frame count in "+path.u8string());
}

int main() try {
    auto out=projectRoot()/"runs"/("recording_"+std::to_string(
        std::chrono::steady_clock::now().time_since_epoch().count()));
    fs::create_directories(out);
    Recorder recorder(out,20);
    for (int i=0;i<24;++i) {
        cv::Mat raw=synthetic(i), view=raw.clone();
        cv::rectangle(view,cv::Rect(10,10,60,60),cv::Scalar(0,255,0),cv::FILLED);
        if (i==2 || i==14 || i==18) recorder.toggle(raw.size());
        recorder.append(raw,view);
    }
    recorder.stop();
    for (const bool marked : {false,true}) {
        std::string name=marked ? "tracking" : "raw";
        verify(out/(name+".mp4"),12,marked);
        verify(out/(name+"_2.mp4"),6,marked);
    }
    return 0;
} catch (const std::exception& error) {
    std::cerr<<error.what()<<std::endl;
    return 1;
}
