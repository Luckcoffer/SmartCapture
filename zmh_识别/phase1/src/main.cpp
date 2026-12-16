#include "phase1/tracker.hpp"
#include <iostream>
#include <stdexcept>
#include <vector>
using std::string;
using cv::Rect;

Options parse(int argc, char** argv) {
    Options o;
    auto next = [&](int& i) -> string {
        if (++i >= argc) throw std::invalid_argument("Missing argument");
        return argv[i];
    };
    for (int i=1; i<argc; ++i) {
        string arg = argv[i];
        if (arg=="--headless") o.headless=true;
        else if (arg=="--threshold") {
            string s=next(i);
            size_t n;
            o.threshold=std::stod(s,&n);
            if (n!=s.size() || !(o.threshold>=0 && o.threshold<=1))
                throw std::invalid_argument("Threshold must be 0..1");
        } else if (arg=="--roi") {
            auto number = [&]() {
                string s=next(i);
                size_t n;
                int v=std::stoi(s,&n);
                if (n!=s.size()) throw std::invalid_argument("Expected integer ROI");
                return v;
            };
            o.roi=Rect{number(),number(),number(),number()};
        } else if (o.source.empty() && arg.find("--")!=0) o.source=arg;
        else throw std::invalid_argument("Unexpected argument: "+arg);
    }
    if (o.source.empty() || (o.headless && !o.roi && o.source!="demo"))
        throw std::invalid_argument("track demo|CAMERA|VIDEO [--roi X Y W H] [--threshold 0.6] [--headless] (headless video requires ROI)");
    return o;
}


#ifdef _WIN32
int wmain(int argc, wchar_t** wide) try {
    std::vector<string> args;
    for (int i=0; i<argc; ++i) args.push_back(std::filesystem::path(wide[i]).u8string());
    std::vector<char*> argv;
    for (auto& arg : args) argv.push_back(arg.data());
    run(parse(argc,argv.data()));
#else
int main(int argc,char** argv) try {
    run(parse(argc,argv));
#endif
    return 0;
} catch (const std::exception& e) {
    std::cerr<<e.what()<<'\n';
    return 1;
}
