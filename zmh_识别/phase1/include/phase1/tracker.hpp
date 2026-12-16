#pragma once
#include <opencv2/core.hpp>
#include <filesystem>
#include <optional>
#include <string>

struct Options {
    std::string source;
    std::optional<cv::Rect> roi;
    double threshold = .6;
    bool headless = false;
};


std::filesystem::path projectRoot();
std::filesystem::path run(const Options& options);
cv::Mat synthetic(int index, bool visible=true);
