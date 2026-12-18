"""AV1 display-grain regression. No network, GPU or installed codec required.

For a second run through the pinned OBU parser and actual AVFrame clones,
set AV1_FFMPEG_INCLUDE, AV1_AVUTIL (library file), AV1_VULKAN_INCLUDE and
AV1_VT_SOURCE (directory with the four original decoder files).
"""
import base64
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import sys

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "subsystems/media/patches/videotoolbox-gen12-av1-and-64-bindings.patch"
UPSTREAM = Path(os.environ["AV1_VT_SOURCE"]) if os.getenv("AV1_VT_SOURCE") else None
TEXT = PATCH.read_text()
ADDED = "\n".join(line[1:] for line in TEXT.splitlines() if line.startswith("+"))

PATCHED = "\n".join(line[1:] for line in TEXT.splitlines() if line.startswith((" ", "+")))


def check_patch(work):
    runpy.run_path(str(PATCH.parents[1] / "shaders/av1_grain.py"))["check"]()
    # A stripped CI PATH still needs system build tools after the shader check.
    if not os.environ.get("PATH"):
        os.environ["PATH"] = os.defpath
    stats = subprocess.check_output(["git", "apply", "--numstat", PATCH], cwd=work, text=True)
    assert {s.split("\t")[-1] for s in stats.splitlines()} == {
        "videotoolbox/intelxeav1.c", "videotoolbox/vtdirect.c", "videotoolbox/vtdirect_av1.c"}
    for code in ("std_pic.pFilmGrain = NULL", "std_pic.flags.apply_grain = 0",
                 "F->apply_grain && !v->av1prof.filmGrainSupport",
                 "s->ten ? VK_VIDEO_COMPONENT_BIT_DEPTH_10_BIT_KHR",
                 "VK_VIDEO_CHROMA_SUBSAMPLING_420_BIT_KHR, depth, depth",
                 "if (route >= 0 && !v) r = cpu_copy", "s->last_alloc->pts != pts",
                 "sample->shown >= 0", "VTD_ERROR", "vtd_attach_grain(f, F)",
                 "src->opaque != &vtd_sw_grain_tag", "av_film_grain_params_create_side_data"):
        assert code in ADDED, code
    assert ADDED.index("pav1.filmGrainSupport = VK_FALSE") < ADDED.index(
        "caps(G.pd, &prof, &vc) != VK_SUCCESS") < ADDED.index("AV_CODEC_EXPORT_DATA_FILM_GRAIN")
    assert TEXT.index("route = fg_route") < TEXT.index("v = gpu_copy")
    assert "if (v) s->fg_gpu++;" in ADDED
    assert 'getenv("INTELXEAV1_FG_GPU")' in ADDED
    assert "(uint32_t)nimg + 1, sig }" in ADDED and "s->advance" not in ADDED
    assert "vkf->sem_value[i]++;" in ADDED and "if (in_place)" not in ADDED
    assert "VK_ACCESS_2_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT" in ADDED
    assert "VK_ACCESS_2_SHADER_STORAGE_WRITE_BIT, VK_PIPELINE_STAGE_2_HOST_BIT" in ADDED
    assert "fg ? fg->source.buf : im->buf" in ADDED
    if UPSTREAM is not None:
        for name in ("vtdirect.c", "intelxeav1.c", "vtdirect_av1.c"):
            shutil.copyfile(UPSTREAM / name, work / name)
        subprocess.run(["git", "apply", "--check", "-p2", PATCH], cwd=work, check=True)
        subprocess.run(["git", "apply", "-p2", PATCH], cwd=work, check=True)
        direct = (work / "vtdirect.c").read_text().split("static int decode_av1_frame(")[1]
        assert direct.index("vtd_attach_grain(f, F)") < direct.index("slot_frame[F->dpb] = av_frame_clone(f)")
        assert "shown = av_frame_clone(src)" in direct
        decoder = (work / "intelxeav1.c").read_text().split("static void copy_and_emit(")[1].split("\n}")[0]
        assert decoder.count("emit_held(") == 1 and "r ? NULL : pb, v" in decoder
        assert decoder.index("hold = av_frame_clone(pic)") < decoder.index("v = gpu_copy")
        assert "if (!v) av_frame_free(&hold)" in decoder
        copy = (work / "intelxeav1.c").read_text().split("static uint64_t gpu_copy(")[1].split("\n}")[0]
        sequence = ["copy_source(", "copy_layout(", "import_surface(", "copy_wait(", "fg_prepare(", "s->vk.Copy(", "fg_dispatch(",
                    "s->vk.End(", "s->vk.Submit(", "s->cmd_value[slot] = v"]
        assert [copy.index(op) for op in sequence] == sorted(copy.index(op) for op in sequence)
        assert "av_hwframe_transfer_data" not in copy


# libaom lossless color=0x5482c4:size=70x66, film-grain-test=4/15.
# Hash the active NV12/P010 bytes from libdav1d -filmgrain 1. With grain
# off these OBUs decode to the constants in the C harness, including low
# 10-bit precision. Width/height leave partial blocks in both directions.
VECTORS = {
    (8, 4): ("a52fcae0ccf9dda59f6fa9d684e8a8ce4f235216100382e06b44f0a643b2a4c3",
               "EgAKCgAAAAM0WCbXyAYyowEQAIAAbCvkQABiJNZI/m06ba5Z6k4iTpplIgACiQNqRCtoryvx7ZNQ1TJ2"
               "MiAAML5suoK8nsTa1vjvFxFTVfDu8FCQ7pDt0kxMqtGtkO3Q3Xbvz47tXi+v75BvT9BwL47Oz29vr+5s"
               "jOwvT5HIGFAQEI+xsBAvsA+ux4+Pz3BPrZfMMA+P7wxwEQGBAIDAgEAASxh1Cta8a4wLYvuHnMX+tLFA"
               ),
    (8, 15): ("4cb644d40ae8dd1113eb7fde1f50d0f4d091d6c8076e4af030b81c72efe94160",
               "EgAKCgAAAAM0WCbXyAYyRBAAgABsK8QBg9CuLs2wDpDWc89ulxBQTQ9wMC3Ur9AONOdQUG0Pb/AN1M/Q"
               "DjTpKQAASxh1Cta8a4wLYvuHnMX+tLFA"
               ),
    (10, 4): ("04a6588fca505bfb6ba96b4f59992dfc2c4e63da54c7abd99f032b0ae5e4a918",
               "EgAKCgAAAAM0WCbXygYypAEQAIAAbCvkQABiJNZI/m06ba5Z6k4iTpplIgACiQNqRCtoryvx7ZNQ1TJ2"
               "MiAAML5suoK8nsTa1vjvFxFTVfDu8FCQ7pDt0kxMqtGtkO3Q3Xbvz47tXi+v75BvT9BwL47Oz29vr+5s"
               "jOwvT5HIGFAQEI+xsBAvsA+ux4+Pz3BPrZfMMA+P7wxwEQGBAIDAgEAASxfRsptTIWvq8B2+4ecwwrQa"
               "xQ=="
               ),
    (10, 15): ("ac85a63f98a5afa80c99bcf3315b538681adffc23978d68fb8bc47001f24d007",
               "EgAKCgAAAAM0WCbXygYyRRAAgABsK8QBg9CuLs2wDpDWc89ulxBQTQ9wMC3Ur9AONOdQUG0Pb/AN1M/Q"
               "DjTpKQAASxfRsptTIWvq8B2+4ecwwrQaxQ=="
               ),
}

PRELUDE = r"""
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef WITH_AVUTIL
#include <libavutil/film_grain_params.h>
#include "vtdirect_av1.h"
#else
// Only fields used by the scalar kernel. No foreign ABI in standalone mode.
enum { AV_FILM_GRAIN_PARAMS_AV1=1, AVCOL_SPC_RGB=0, AV_FRAME_DATA_FILM_GRAIN_PARAMS=1 };
typedef struct {
    int num_y_points, num_uv_points[2], scaling_shift, grain_scale_shift;
    int ar_coeff_lag, ar_coeff_shift, overlap_flag, limit_output_range;
    int chroma_scaling_from_luma, uv_mult[2], uv_mult_luma[2], uv_offset[2];
    uint8_t y_points[14][2], uv_points[2][10][2];
    int8_t ar_coeffs_y[24], ar_coeffs_uv[2][25];
} AVFilmGrainAOMParams;
typedef struct {
    int bit_depth_luma, bit_depth_chroma, type, color_space;
    uint64_t seed;
    struct { AVFilmGrainAOMParams aom; } codec;
} AVFilmGrainParams;
typedef struct { void *data; size_t size; } AVFrameSideData;
typedef struct { void *opaque; AVFrameSideData *sd; } AVFrame;
static char vtd_sw_grain_tag;
static AVFrameSideData *av_frame_get_side_data(const AVFrame *f, int type) {
    assert(type == AV_FRAME_DATA_FILM_GRAIN_PARAMS);
    return f->sd;
}
#endif
"""

HARNESS = r"""
static AVFilmGrainAOMParams curves = {
    .num_y_points=9, .num_uv_points={9,9}, .overlap_flag=1,
    .scaling_shift=11, .ar_coeff_lag=3, .ar_coeff_shift=8,
    .uv_mult={128,128}, .uv_mult_luma={192,192}, .uv_offset={256,256},
    .y_points={{16,0},{24,137},{53,146},{63,155},{78,155},{107,150},{122,147},{136,147},{166,153}},
    .uv_points={
        {{16,0},{20,72},{27,82},{33,91},{69,121},{95,143},{108,154},{134,169},{147,177}},
        {{16,0},{24,95},{54,93},{65,94},{79,98},{109,107},{124,119},{139,136},{169,170}}},
    .ar_coeffs_y={7,-9,2,4,7,-12,7,-18,18,-30,-27,-42,13,-20,7,-18,6,107,55,-2,-4,-9,-22,113},
    .ar_coeffs_uv={
        {-3,-1,-4,3,-6,-2,3,1,-4,-10,-10,-5,-5,-3,-1,-13,-28,-25,-31,-6,-4,14,-64,66,0},
        {0,4,-3,13,0,1,-3,0,-3,-10,-68,-4,-2,-5,2,-3,-20,62,-31,0,-4,-1,-8,-29,0}}
};
static AVFilmGrainAOMParams from_y = {
    .num_y_points=1, .y_points={{0,96}}, .chroma_scaling_from_luma=1,
    .overlap_flag=1, .scaling_shift=11, .ar_coeff_lag=2, .ar_coeff_shift=7,
    .ar_coeffs_y={5,-15,-10,-19,0,-12,6,51,30,-5,-12,56},
    .ar_coeffs_uv={{2,2,-24,-5,1,1,-18,37,-2,0,-15,39,-70},
                   {2,3,-24,-5,-1,0,-18,38,-2,0,-15,39,-55}}
};

// Compare the actual SSBO payload against the original scalar generator,
// including zero after a chroma XOR, all AR lags, and the last 4K block.
static void check_upload(int depth) {
    fg_init_cycle();
    for (unsigned seed=0; seed<65536; seed++) {
        unsigned state=seed;
        int base=fg_start(seed);
        for (int j=0; j<3; j++) {
            int draw=fg_random(&state,11);
            assert(fg_cycle.gaussian[base+j]==fg_gaussian[draw]);
            assert(fg_cycle.rnd[base+j]==(draw>>3));
        }
    }
    FGUpload *u=malloc(sizeof *u + 120*68);
    assert(u);
    FGParams pc={.width=3840,.height=2160,.ten=depth==10,.columns=120};
    AVFilmGrainParams p={.type=AV_FILM_GRAIN_PARAMS_AV1,.color_space=2};
    const unsigned seeds[]={0,1,0xb524,0x49d8,45231,65535};
    for (int lag=0; lag<=3; lag++) for (int j=0; j<6; j++) {
        p.seed=seeds[j];
        AVFilmGrainAOMParams *a=&p.codec.aom;
        *a=j&1 ? curves : from_y;
        a->ar_coeff_lag=lag;
        a->ar_coeff_shift=6+(j%4);
        a->grain_scale_shift=j%4;
        a->limit_output_range=j&1;
        a->overlap_flag=j&1;
        a->ar_coeffs_uv[0][2*lag*(lag+1)]=-128;
        a->ar_coeffs_uv[1][2*lag*(lag+1)]=127;
        fg_pack(u,&pc,&p);
        assert(pc.active_mask==7 && pc.overlap==(j&1) && pc.from_y==!(j&1));
        assert(pc.hi[1]==((j&1) ? 240<<(depth-8) : (1<<depth)-1));
        FGTile y,uv;
        for (int k=0; k<3; k++) {
            fg_texture(k?uv:y,y,&p,k,depth);
            if (!k) assert(!memcmp(u->tile,y,sizeof y));
            else for (int r=0; r<38; r++)
                assert(!memcmp(u->tile+82*73+((k-1)*38+r)*44,uv[r],44*sizeof(int16_t)));
            uint8_t lut[1024];
            int c=pc.from_y?0:k;
            fg_curve(lut,c?a->uv_points[c-1]:a->y_points,c?a->num_uv_points[c-1]:a->num_y_points,1<<(depth-8));
            assert(!memcmp(lut,u->scale[c],1<<depth));
        }
        for (int r=0;r<68;r++) {
            unsigned state=p.seed ^ (((37*r+178)&255)<<8) ^ ((173*r+105)&255);
            for (int x=0;x<120;x++) assert(u->rnd[r*120+x]==fg_random(&state,8));
        }
    }
    free(u);
}

int main(int argc, char **argv) {
    assert(argc == 3);
    int depth=atoi(argv[1]), ten=depth==10, mode=atoi(argv[2]);
    check_upload(depth);
    AVFilmGrainParams p={.type=AV_FILM_GRAIN_PARAMS_AV1, .seed=45231, .color_space=2,
                         .bit_depth_luma=depth, .bit_depth_chroma=depth};
    p.codec.aom=mode==4 ? curves : from_y;
    AVFrame empty={0};
    const AVFilmGrainParams *q;
    assert(fg_route(&empty, depth, &q)==0 && !q);
    empty.opaque=&vtd_sw_grain_tag;
    assert(fg_route(&empty, depth, &q)<0 && !q);
#ifdef WITH_AVUTIL
    static Av1dState state;
    static Av1dSample sample;
    uint8_t obu[512];
    size_t len=fread(obu,1,sizeof obu,stdin);
    av1d_init(&state);
    assert(av1d_parse_sample(&state,obu,len,&sample)==AV1D_PICTURE);
    AVFrame *f=av_frame_alloc();
    assert(f && (f->buf[0]=av_buffer_alloc(8)));
    f->data[0]=f->buf[0]->data;
    assert(vtd_attach_grain(f,&sample.f[0])==0);
    AVFrame *slot=av_frame_clone(f);
    av_frame_free(&f);
    memset(&sample,0,sizeof sample);
    assert(slot);
    AVFrame *shown=av_frame_clone(slot);
    av_frame_free(&slot);
    assert(shown && fg_route(shown,depth,&q)==1);
    assert(q->seed==p.seed && q->bit_depth_luma==depth && q->width==70 && q->height==66);
#else
    AVFrameSideData sd={&p,sizeof p-1};
    empty.sd=&sd;
    assert(fg_route(&empty, depth, &q)<0);
    sd.size=sizeof p;
    empty.opaque=NULL;
    assert(fg_route(&empty, depth, &q)==0 && !q); // never grain hardware output twice
    empty.opaque=&vtd_sw_grain_tag;
    assert(fg_route(&empty, depth, &q)==1);
#endif
    uint8_t src[2][66*160], before[2][66*160], dst[2][66*160];
    memset(src,0xac,sizeof src);
    memset(dst,0xde,sizeof dst);
    FGPlane planes[2]={{src[0],dst[0],144,152},{src[1],dst[1],150,158}};
    for (int k=0;k<2;k++) for (int y=0;y<(66>>k);y++) for (int x=0;x<70;x++) {
        int v=k ? (x%2 ? 103 : 164) : 122;
        if (ten) v=(k ? (x%2 ? 414 : 657) : 491)<<6;
        uint8_t *row=src[k]+y*planes[k].in_stride;
        row[x*(1+ten)]=(uint8_t)v;
        if (ten) row[2*x+1]=v>>8;
    }
    memcpy(before,src,sizeof src);
    assert(fg_render(q,depth,70,66,planes)==0 && !memcmp(before,src,sizeof src));
    for (int k=0;k<2;k++) for (int y=0;y<(66>>k);y++) {
        uint8_t *row=dst[k]+y*planes[k].out_stride;
        fwrite(row,1,70*(1+ten),stdout);
        for (size_t x=70*(1+ten);x<planes[k].out_stride;x++) assert(row[x]==0xde);
        if (ten) for (int x=0;x<70;x++) assert(!(row[2*x]&63));
    }
    assert(fg_render(NULL,depth,70,66,planes)<0);
    p.codec.aom=curves;
    p.codec.aom.y_points[1][0]=16;
    assert(fg_render(&p,depth,70,66,planes)<0);
    p.codec.aom=curves;
    p.codec.aom.ar_coeff_lag=4;
    assert(fg_render(&p,depth,70,66,planes)<0);
#ifdef WITH_AVUTIL
    av_frame_remove_side_data(shown,AV_FRAME_DATA_FILM_GRAIN_PARAMS);
    assert(fg_route(shown,depth,&q)<0);
    av_frame_free(&shown);
#endif
}
"""



def check_package(work):
    import zipfile
    from unittest.mock import patch

    script = PATCH.parents[1] / "build_videotoolbox_flmh.py"
    builder = runpy.run_path(str(script))
    package = builder["package_videotoolbox"]
    assert "zip_sha = package_videotoolbox(stage_dir," in script.read_text()
    stage = work / "intelxe-videotoolbox-flmh"
    stage.mkdir()
    target = work / "video.zip"
    name = "THIRD-PARTY-NOTICES.txt"
    # Exercise the same packager on hosts without macOS ditto.
    def pack(src, dest):
        with zipfile.ZipFile(dest, "w") as archive:
            for member in src.iterdir():
                archive.write(member, src.name + "/" + member.name)
        return hashlib.sha256(dest.read_bytes()).hexdigest()

    zipper = builder["zip_and_sha256"] if shutil.which("ditto") else pack
    with patch.dict(package.__globals__, zip_and_sha256=zipper):
        digest = package(stage, target)
    assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    block = ADDED.split("BSD-2-Clause.\n/*\n")[1].split("\n */")[0]
    license_text = "\n".join(line[3:] for line in block.splitlines())
    notice = (stage / name).read_bytes()
    assert b"dav1d" in notice and b"BSD-2-Clause" in notice
    assert notice.decode().endswith(license_text + "\n")
    with zipfile.ZipFile(target) as archive:
        assert archive.read(stage.name + "/" + name) == notice

    # A broken archiver must not replace a previously validated artifact.
    for damaged in (None, b"truncated"):
        def broken(src, dest):
            if damaged is None:
                (src / name).unlink()
            else:
                (src / name).write_bytes(damaged)
            return pack(src, dest)
        with patch.dict(package.__globals__, zip_and_sha256=broken):
            try:
                package(stage, target)
            except ValueError as error:
                assert "dav1d" in str(error)
            else:
                raise AssertionError("ZIP with missing or truncated notice was accepted")
        assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    for filename, payload in (("vtdec.dSYM/Contents/info", b"debug"),
                              ("nested/tool", b"\0/" + b"Users/example/source.c"),
                              ("lib.dylib", b"\0" + os.fsencode(Path.home()))):
        def leaking(src, dest):
            pack(src, dest)
            with zipfile.ZipFile(dest, "a", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(src.name + "/" + filename, payload)
            return hashlib.sha256(dest.read_bytes()).hexdigest()
        with patch.dict(package.__globals__, zip_and_sha256=leaking):
            try:
                package(stage, target)
            except ValueError as error:
                assert "Private" in str(error)
            else:
                raise AssertionError("Private ZIP member was accepted")
        assert digest == hashlib.sha256(target.read_bytes()).hexdigest()
    print("dav1d ZIP notice OK (missing and truncated rejected)")


# Compile the actual inheritance check even with no upstream or SDK installed.
SLOT_TYPES = r"""
#include <assert.h>
#include <stdint.h>
enum { NUM_REF_FRAMES=8, REFS_PER_FRAME=7, AV1D_SLOTS=9 };
typedef struct {
    uint16_t grain_seed;
    uint8_t point_y_value[14], point_cb_value[10], point_cr_value[10];
    uint8_t num_y_points, num_cb_points, num_cr_points;
    struct { int chroma_scaling_from_luma; } flags;
} StdVideoAV1FilmGrain;
typedef struct { int valid, pic, dpb, grain_apply; StdVideoAV1FilmGrain grain; } Av1dRef;
typedef struct { Av1dRef ref[8]; } Av1dState;
typedef struct { int ref_frame_idx[7], grain_apply; StdVideoAV1FilmGrain grain; } Hdr;
"""
SLOT_CASES = r"""
int main(void) {
    Av1dState s={0};
    Hdr h={.ref_frame_idx={0,0,0,0,0,0,3}};
    Av1dRef *r=&s.ref[3];
    *r=(Av1dRef){.valid=1,.pic=1,.dpb=2,.grain_apply=1,
                 .grain={.grain_seed=42,.num_y_points=2,.point_y_value={16,32}}};
    s.ref[4]=*r; // same image, but index 4 is outside this frame's list
    assert(inherit_grain(&s,&h,4,71)<0);
    r->grain_apply=0;
    assert(inherit_grain(&s,&h,3,71)<0);
    r->grain_apply=1;
    r->pic=0;
    assert(inherit_grain(&s,&h,3,71)<0);
    r->pic=1;
    r->grain.point_y_value[1]=16;
    assert(inherit_grain(&s,&h,3,71)<0 && !h.grain_apply);
    r->grain.point_y_value[1]=32;
    assert(inherit_grain(&s,&h,3,71)==0 && h.grain_apply);
    assert(h.grain.grain_seed==71 && r->grain.grain_seed==42);
    assert(h.grain.point_y_value[1]==32);
}
"""

# Same lossless libaom key frame as VECTORS[8,4], plus a variant with
# apply_grain cleared. Inter OBUs name only slot 0 and load a fresh seed.
TRACK_TYPES = r"""
#include <assert.h>
#include <stdio.h>
#include "vtdirect_av1.h"
enum { AV_CODEC_EXPORT_DATA_FILM_GRAIN=8 };
typedef struct { uint8_t *data; int size; } AVPacket;
typedef struct { int export_side_data; } Codec;
typedef struct { Codec *av; Av1dState fg_state; Av1dSample *fg_sample; int fg_synced; } Dec;
"""
TRACK_CASES = r"""
int main(void) {
    static Av1dSample sample;
    uint8_t key[512];
    AVPacket full={key,(int)fread(key,1,sizeof key,stdin)};
    uint8_t plain[]={PLAIN_KEY};
    uint8_t inter[]={INTER};
    AVPacket clean={plain,sizeof plain}, reuse={inter,sizeof inter};
    for (int sw=0;sw<=1;sw++) {
        Codec codec={sw ? AV_CODEC_EXPORT_DATA_FILM_GRAIN : 0};
        Dec s={.av=&codec,.fg_sample=&sample,.fg_synced=1};
        av1d_init(&s.fg_state);
        assert(track_grain(&s,&clean)==FG_PLAIN);
        assert(s.fg_state.ref[0].pic && !s.fg_state.ref[0].grain_apply);
        assert(track_grain(&s,&reuse)==FG_INVALID && sample.nframes==0);
        assert(track_grain(&s,&full)==(sw ? FG_SOFTWARE : FG_PLAIN));
        assert(s.fg_state.ref[1].grain_apply);
        inter[16]=0x82; // film_grain_params_ref_idx = 1
        assert(track_grain(&s,&reuse)==FG_INVALID && sample.nframes==0);
        inter[16]=0x80;
        assert(track_grain(&s,&reuse)==(sw ? FG_SOFTWARE : FG_PLAIN));
        assert(sample.f[0].apply_grain && sample.f[0].grain.grain_seed==48612);
        assert(s.fg_state.ref[0].grain.grain_seed==45231);
    }
}
"""


def references(work):
    start = ADDED.index("static int grain_points_valid")
    checks = ADDED[start:ADDED.index("static int film_grain_params", start)]
    source = work / "refs.c"
    source.write_text(SLOT_TYPES + checks + SLOT_CASES)
    command = [shutil.which("clang") or "cc", "-std=c11", source, "-o", work / "refs"]
    subprocess.run(command, check=True)
    subprocess.run([work / "refs"], check=True)
    print("AV1 grain reference validation OK")
    assert 'return fail(s, AV1D_ERROR, "invalid AV1 film grain' in ADDED
    assert "return b->err ? -1 : inherit_grain(s, h, idx, seed)" in ADDED
    error = ADDED.split("if (needs_grain == FG_INVALID) {")[1].split("}")[0]
    assert "av_packet_unref(s->pkt)" in error and "kVTVideoDecoderBadDataErr" in error and "return;" in error
    assert "if (track_grain(s, p) == FG_INVALID)" in ADDED
    if UPSTREAM is None:
        return
    include = Path(os.getenv("AV1_VULKAN_INCLUDE", ROOT.parent / "upstream/deps/Vulkan-Headers/include"))
    if not (include / "vk_video/vulkan_video_codec_av1std.h").is_file() and not os.getenv("AV1_VULKAN_INCLUDE"):
        print("Vulkan headers unavailable, OBU parser integration skipped")
        return
    start = ADDED.index("enum { FG_INVALID")
    track = ADDED[start:ADDED.index("\n}", start)+2]
    def array(hex_data):
        return ",".join(map(str, bytes.fromhex(hex_data)))
    cases = TRACK_CASES.replace("PLAIN_KEY", array(
        "12000a0a00000003345826d7c80632181000800000004b18750ad6bc6b8c0b62fb879cc5feb4b140"))
    cases = cases.replace("{INTER}", "{" + array("120032143003808000004680004037bc809d221404c73914") + "}")
    source.write_text(TRACK_TYPES + track + cases)
    subprocess.run(command + ["-I", include, "-I", UPSTREAM, work / "vtdirect_av1.c"], check=True)
    subprocess.run([work / "refs"], input=base64.b64decode(VECTORS[8, 4][1]), check=True)
    print("AV1 OBU parser + track_grain OK (hardware and export modes)")


def copy_checks(work):
    # Keep unchanged context lines within the contiguous validation hunk.
    helpers = PATCHED[PATCHED.index("static VkResult copy_wait("):PATCHED.index("static int copy_engine_fini(")]
    helpers += PATCHED[PATCHED.index("static int copy_source("):PATCHED.index("static uint64_t gpu_copy(")]
    (work / "copy_checks.h").write_text(helpers)
    binary = work / "copy_checks"
    subprocess.run([shutil.which("clang") or "cc", "-std=c11", "-Wall", "-Werror", "-Wno-multichar",
                    "-I", work, ROOT / "tests/av1_copy_checks.c", "-o", binary], check=True)
    subprocess.run([binary], check=True)
    print("GPU timeout retention, device loss and copy layout guards OK")


def native_copy_checks(work, build):
    # Include the actual patched decoder, exercising dispatch, IOSurface, AVFrame
    # and both copy entry points. Only the device calls and VT client are injected.
    vt = build / "intel-gpu-macos-driver/videotoolbox"
    kit = build / "intelxe-videotoolbox-flmh"
    libs = []
    for name in ("libavcodec.63.dylib", "libavutil.61.dylib"):
        (work / name).symlink_to(kit / name)
        libs.append(work / name)
    binary = work / "copy_native"
    subprocess.run(["clang", "-O2", "-Wall", "-Wno-deprecated-declarations", "-I", vt,
                    "-I", build / "ffmpeg-build/install/include", "-I", build / "mesa/include",
                    ROOT / "tests/av1_copy_native.c", *sorted(vt.glob("vtdirect*.c")), *libs,
                    "-framework", "CoreFoundation", "-framework", "CoreMedia", "-framework", "CoreVideo",
                    "-framework", "VideoToolbox", "-framework", "IOSurface", "-o", binary], check=True)
    subprocess.run([binary], check=True)
    print("Native GPU submission, VT timeout, destruction and CVPixelBuffer rejection OK")


def pixels(work, native):
    types = ADDED[ADDED.index("// The CPU and av1_grain.comp"):ADDED.index('"grain shader ABI");')+len('"grain shader ABI");')]
    kernel = PATCHED[PATCHED.index("// AV1 section"):PATCHED.index("// End AV1 grain kernel")]
    route = ADDED[ADDED.index("static int fg_route"):ADDED.index("static OSStatus cpu_copy")]
    mapping, flags = "", []
    if native:
        start = ADDED.index("\nchar vtd_sw_grain_tag;")
        mapping = ADDED[start:ADDED.index("\n}", start)+2]
        library = Path(os.environ["AV1_AVUTIL"]).resolve()
        (work / library.name).symlink_to(library)  # @loader_path in the staged dylib
        flags = ["-DWITH_AVUTIL", "-I", UPSTREAM, "-I", os.environ["AV1_FFMPEG_INCLUDE"],
                 "-I", os.environ["AV1_VULKAN_INCLUDE"], work / "vtdirect_av1.c",
                 library]
    source = work / "grain.c"
    source.write_text("\n".join([PRELUDE, types, kernel, mapping, route, HARNESS]))
    binary = work / "grain"
    subprocess.run([shutil.which("clang") or "cc", "-std=c11", "-O2", "-Wall",
                    source, *flags, "-o", binary], check=True, cwd=work)
    for (depth, mode), (expected, obu) in VECTORS.items():
        data = subprocess.check_output([binary, str(depth), str(mode)], input=base64.b64decode(obu))
        assert hashlib.sha256(data).hexdigest() == expected, (depth, mode, native)
    print("AV1 NV12/P010 reference pixels OK", "(AVFrame clones)" if native else "(standalone)")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        check_patch(work)
        copy_checks(work)
        check_package(work)
        references(work)
        pixels(work, False)
        if UPSTREAM is not None and os.environ.get("AV1_AVUTIL"):
            pixels(work, True)
    build = Path(os.getenv("AV1_VT_BUILD", PATCH.parents[1] / "build_videotoolbox")).resolve()
    if sys.platform == "darwin" and ("AV1_VT_BUILD" in os.environ or
                                     (build / "intelxe-videotoolbox-flmh/vtdec").is_file()):
        with tempfile.TemporaryDirectory() as folder:
            native_copy_checks(Path(folder), build)
