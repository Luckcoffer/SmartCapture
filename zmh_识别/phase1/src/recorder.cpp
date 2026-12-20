#include "phase1/recorder.hpp"
#include <opencv2/highgui.hpp>
#include <opencv2/imgproc.hpp>
#include <iostream>
#include <stdexcept>

Recorder::Recorder(const std::filesystem::path& directory, double sourceFps)
    : out(directory), fps(sourceFps>0 && sourceFps<=240 ? sourceFps : 30.0) {}

void Recorder::toggle(cv::Size size) {
    if (active()) {
        stop();
        return;
    }
    ++segment;
    const std::string suffix=segment==1 ? ".mp4" : "_"+std::to_string(segment)+".mp4";
    const auto original=(out/("raw"+suffix)).u8string();
    const auto annotated=(out/("tracking"+suffix)).u8string();
    const int codec=cv::VideoWriter::fourcc('m','p','4','v');
    resolution=size;
    if (!raw.open(original,codec,fps,size) || !marked.open(annotated,codec,fps,size)) {
        raw.release();
        marked.release();
        throw std::runtime_error("Cannot open MP4 writers in "+out.u8string());
    }
    std::cout<<"Recording "<<original<<" and "<<annotated<<" ("<<fps<<" fps)"<<std::endl;
}

void Recorder::append(const cv::Mat& original, const cv::Mat& annotated) {
    if (!active()) return;
    if (original.size()!=resolution || annotated.size()!=resolution)
        throw std::runtime_error("Frame size changed during recording");
    raw.write(original);
    marked.write(annotated);
}

void Recorder::show(const char* window, const cv::Mat& annotated) const {
    if (!active()) {
        cv::imshow(window,annotated);
        return;
    }
    cv::Mat display=annotated.clone();
    cv::putText(display,"REC",cv::Point(12,display.rows-14),
                cv::FONT_HERSHEY_SIMPLEX,.8,cv::Scalar(0,0,255),2,cv::LINE_AA);
    cv::imshow(window,display);
}

void Recorder::stop() {
    if (!active()) return;
    raw.release();
    marked.release();
    std::cout<<"Recording stopped"<<std::endl;
}
