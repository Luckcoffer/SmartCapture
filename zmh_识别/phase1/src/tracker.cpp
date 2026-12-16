#include "phase1/tracker.hpp"
#include "phase1/recorder.hpp"
#include <opencv2/video/tracking.hpp>
#include <opencv2/videoio.hpp>
#include <opencv2/highgui.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <optional>
#include <string>
#include <vector>

namespace fs = std::filesystem;
using namespace std::chrono;
using namespace cv;
using std::string;


#include <openssl/evp.h>
#include <iterator>
#include <stdexcept>

fs::path projectRoot() {
#ifdef _WIN32
    if (const auto* path=_wgetenv(L"PHASE1_LOCAL_ROOT")) return fs::path(path);
#endif
#ifdef PHASE1_ROOT
    return fs::u8path(PHASE1_ROOT);
#else
    return fs::current_path();
#endif
}

static void verifyModel(const string& path, const string& expected) {
    std::ifstream file(path,std::ios::binary);
    if (!file) throw std::runtime_error("Missing weights: "+path);
    string data((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
    data.insert(0,"blob "+std::to_string(data.size())+'\0');
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length=0;
    if (!EVP_Digest(data.data(),data.size(),digest,&length,EVP_sha1(),nullptr))
        throw std::runtime_error("Model digest failed");
    constexpr char hex[]="0123456789abcdef";
    string actual;
    for (unsigned i=0;i<length;++i) {
        actual+=hex[digest[i]>>4];
        actual+=hex[digest[i]&15];
    }
    if (actual!=expected) throw std::runtime_error("Unexpected weights: "+path);
}

void save(const fs::path& path, const Mat& frame) {
    std::vector<uchar> bytes;
    if (!imencode(".png",frame,bytes)) throw std::runtime_error("PNG encoding failed");
    std::ofstream file(path,std::ios::binary);
    file.write(reinterpret_cast<const char*>(bytes.data()),bytes.size());
    file.close();
    std::ifstream in(path,std::ios::binary);
    std::vector<uchar> data(bytes.size());
    if (!file || !in.read(reinterpret_cast<char*>(data.data()),data.size()) ||
        data!=bytes || norm(imdecode(data,IMREAD_COLOR),frame,NORM_INF)!=0)
        throw std::runtime_error("PNG verification failed: "+path.u8string());
}

Mat synthetic(int i, bool visible) {
    Mat frame(360,640,CV_8UC3,Scalar::all(45));
    if (visible) {
        int x=100+4*i;
        rectangle(frame,Point(x,100),Point(x+100,240),Scalar(55,175,235),FILLED);
        putText(frame,"BOX",Point(x+8,185),0,1.3,Scalar::all(0),3);
    }
    return frame;
}

bool inside(Rect b, Size size, int minimum) {
    return b.width>=minimum && b.height>=minimum && b.x>=0 && b.y>=0 &&
           b.x<=size.width-b.width && b.y<=size.height-b.height;
}

namespace {
struct CameraSelection {
    Point start, end;
    bool dragging=false, ready=false;

    static void mouse(int event, int x, int y, int, void* data) {
        auto& s=*static_cast<CameraSelection*>(data);
        if (event==EVENT_LBUTTONDOWN) {
            s.start=s.end=Point(x,y);
            s.dragging=true;
            s.ready=false;
        } else if (s.dragging) {
            s.end=Point(x,y);
            if (event==EVENT_LBUTTONUP) {
                s.dragging=false;
                s.ready=true;
            }
        }
    }
};

// Use the displayed frame for initialization, without pausing camera capture.
bool selectCameraTarget(VideoCapture& cap, Mat& frame, Rect& box, steady_clock::time_point& received,
                        Recorder& recorder) {
    const string window="Camera | Drag to track | R: record | Q: quit";
    CameraSelection selection;
    namedWindow(window,WINDOW_AUTOSIZE);
    struct WindowGuard {
        const string& name;
        ~WindowGuard() {
            try { destroyWindow(name); } catch (const cv::Exception&) {}
        }
    } guard{window};
    setMouseCallback(window,CameraSelection::mouse,&selection);
    bool retry=false;
    for (;;) {
        if (!cap.read(frame)) throw std::runtime_error("Camera preview: no frame");
        received=steady_clock::now();
        Mat preview=frame.clone();
        if (selection.dragging)
            rectangle(preview,selection.start,selection.end,Scalar(0,255,160),2);
        const string hint=retry ? "Too small - drag a larger box" : "LIVE | Drag to track | R: record | Q: quit";
        rectangle(preview,Point(0,0),Point(preview.cols,32),Scalar::all(0),FILLED);
        putText(preview,hint,Point(8,22),FONT_HERSHEY_SIMPLEX,.55,Scalar::all(255),1,LINE_AA);
        recorder.show(window.c_str(),preview);
        const int key=waitKey(10)&255;
        if (key==27 || key=='q' || key=='Q' || getWindowProperty(window,WND_PROP_VISIBLE)==0)
            return false;
        if (key=='r' || key=='R') recorder.toggle(frame.size());
        if (selection.ready) {
            box=Rect(selection.start,selection.end) & Rect(Point(),frame.size());
            // The tracking loop writes this frame once with its initial box.
            if (inside(box,frame.size(),5)) return true;
            selection.ready=false;
            retry=true;
        }
        recorder.append(frame,preview);
    }
}
}

fs::path run(const Options& o) {
    TrackerNano::Params params;
    params.backbone="models/nanotrack_backbone_sim.onnx";
    params.neckhead="models/nanotrack_head_sim.onnx";
    // OpenCV DNN on Windows may fail to open non-ASCII absolute paths.
    const auto cwd=fs::current_path();
    fs::current_path(projectRoot());
    Ptr<TrackerNano> tracker;
    try {
        verifyModel(params.backbone,"17277ccff4a1525c2f3fc581c573a7f86afbff44");
        verifyModel(params.neckhead,"a5deab14e371b7c4a0a76e0a10630e9af853b2b1");
        tracker=TrackerNano::create(params);
    } catch (...) {
        fs::current_path(cwd);
        throw;
    }
    fs::current_path(cwd);
    bool demo=o.source=="demo";
    bool camera=o.source.find_first_not_of("0123456789")==string::npos;
    VideoCapture cap;
    if (camera) cap.open(std::stoi(o.source));
    else if (!demo) cap.open(o.source);
    if (!demo && !cap.isOpened()) throw std::runtime_error("Cannot open "+o.source);

    Rect box;
    Mat selectedFrame;
    steady_clock::time_point selectedAt;
    const bool liveSelection=camera && !o.roi && !o.headless;
    auto id=duration_cast<nanoseconds>(system_clock::now().time_since_epoch()).count();
    fs::path out=projectRoot()/"runs"/std::to_string(id);
    if (!fs::create_directories(out)) throw std::runtime_error("Run directory exists");
    std::cout<<fs::absolute(out).u8string()<<std::endl;
    Recorder recorder(out,demo ? 30.0 : cap.get(CAP_PROP_FPS));
    if (liveSelection && !selectCameraTarget(cap,selectedFrame,box,selectedAt,recorder)) {
        recorder.stop();
        return out;
    }
    std::ofstream log(out/"frames.csv");
    log.exceptions(std::ios::failbit|std::ios::badbit);
    log.precision(15);
    log<<"frame,receive_ns,video_ms,W,H,state,score,x,y,w,h,ex,ey,sharpness,update_ms\n";
    bool lost=false;
    int valid=0;
    double error=0;
    for (int i=0; !demo || i<50; ++i) {
        Mat img;
        if (demo) img=synthetic(i);
        else if (!i && liveSelection) img=selectedFrame;
        else if (!cap.read(img)) {
            if (!i || camera) throw std::runtime_error("No frame");
            break;
        }
        const auto received=(!i && liveSelection) ? selectedAt : steady_clock::now();
        auto stamp=duration_cast<nanoseconds>(received.time_since_epoch()).count();
        log<<i<<','<<stamp<<',';
        if (!demo && !camera) log<<cap.get(CAP_PROP_POS_MSEC);
        log<<','<<img.cols<<','<<img.rows<<',';
        std::optional<double> score,ms;
        if (!i) {
            if (demo) box=Rect(100,100,100,140);
            else if (o.roi) box=*o.roi;
            else if (!liveSelection) {
                box=selectROI("ROI",img,false,false);
                destroyWindow("ROI");
            }
            if (!inside(box,img.size(),5)) throw std::invalid_argument("Invalid ROI");
            tracker->init(img,box);
            save(out/"first.png",img);
        } else if (!lost) {
            auto start=steady_clock::now();
            bool ok=tracker->update(img,box);
            ms=std::nearbyint(duration<double,std::milli>(steady_clock::now()-start).count()*100)/100;
            score=tracker->getTrackingScore();
            lost=!(ok && *score>=o.threshold && inside(box,img.size(),1));
        }
        string state=!i ? "manual" : lost ? "review" : "candidate";
        log<<state<<',';
        if (score) log<<*score;
        Mat view=img.clone();
        if (lost) log<<",,,,,,,";
        else {
            double cx=box.x+box.width*.5, cy=box.y+box.height*.5;
            Mat gray,lap;
            cvtColor(img(box),gray,COLOR_BGR2GRAY);
            Laplacian(gray,lap,CV_64F);
            Scalar mean,sd;
            meanStdDev(lap,mean,sd);
            log<<','<<box.x<<','<<box.y<<','<<box.width<<','<<box.height
               <<','<<std::nearbyint((cx/img.cols-.5)*1e5)/1e5
               <<','<<std::nearbyint((cy/img.rows-.5)*1e5)/1e5
               <<','<<std::nearbyint(sd[0]*sd[0]*10)/10;
            rectangle(view,box.tl(),box.br(),Scalar(0,255,160),2);
            if (demo) { ++valid; error+=std::abs(cx-150-4*i); }
        }
        log<<',';
        if (ms) log<<*ms;
        log<<'\n';
        drawMarker(view,Point(img.cols/2,img.rows/2),Scalar::all(255));
        putText(view,std::to_string(i)+" "+state,Point(12,32),0,.75,Scalar(0,190,255),2);
        string suffix=std::to_string(i)+".png";
        if (i%30==0) save(out/("overlay_"+suffix),view);
        if (!o.headless) {
            const char* window="Track | R: record | S: snapshot | Q: quit";
            recorder.show(window,view);
            int key=waitKey(10)&255;
            if (key=='r' || key=='R') recorder.toggle(img.size());
            recorder.append(img,view);
            if (key==27 || key=='q' || key=='Q' || getWindowProperty(window,WND_PROP_VISIBLE)==0) break;
            if (key=='s' || key=='S') save(out/("raw_"+suffix),img);
        }
    }
    recorder.stop();
    log.close();
    if (demo) {
        std::cout<<"valid "<<valid<<" mean horizontal error px "<<error/valid<<'\n';
        if (valid!=50 || error/valid>=10) throw std::runtime_error("Demo failed");
    }
    return out;
}
