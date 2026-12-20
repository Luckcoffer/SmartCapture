#pragma once
#include <opencv2/videoio.hpp>
#include <filesystem>

class Recorder {
public:
    Recorder(const std::filesystem::path& directory, double sourceFps);
    void toggle(cv::Size size);
    void append(const cv::Mat& original, const cv::Mat& annotated);
    void show(const char* window, const cv::Mat& annotated) const;
    void stop();
    bool active() const { return raw.isOpened() && marked.isOpened(); }

private:
    std::filesystem::path out;
    double fps;
    int segment=0;
    cv::Size resolution;
    cv::VideoWriter raw, marked;
};
