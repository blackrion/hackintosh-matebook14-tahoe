// latency probe: N threads each sleep 1 ms in a loop and record the worst wake-up overshoot (us)
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#include <mach/mach_time.h>
static double secs; static double worst[32];
static double now_us(void){ static mach_timebase_info_data_t tb; if(!tb.denom) mach_timebase_info(&tb); return mach_absolute_time()*tb.numer/tb.denom/1e3; }
static void *run(void *a){ int i=(int)(long)a; double end=now_us()+secs*1e6, w=0; while(now_us()<end){ double t=now_us(); usleep(1000); double d=now_us()-t-1000; if(d>w) w=d; } worst[i]=w; return 0; }
int main(int c,char**v){ int n=atoi(v[1]); secs=atof(v[2]); pthread_t t[32]; for(int i=0;i<n;i++) pthread_create(&t[i],0,run,(void*)(long)i); double m=0; for(int i=0;i<n;i++){ pthread_join(t[i],0); if(worst[i]>m) m=worst[i]; } printf("worst wake-up overshoot over %d threads: %.0f us\n", n, m); return 0; }
