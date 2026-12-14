#define GL_SILENCE_DEPRECATION
#include <OpenGL/OpenGL.h>
#include <OpenGL/gl3.h>
#include <mach-o/dyld.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum { FB_W = 64, FB_H = 64 };
enum case_kind { CASE_NONE, CASE_ELEMENTS, CASE_RANGE, CASE_RANGE_OFFSET, CASE_RANGE_REFRESH };

static enum case_kind parse_case(const char *arg) {
    if (strcmp(arg, "elements") == 0) return CASE_ELEMENTS;
    if (strcmp(arg, "range") == 0) return CASE_RANGE;
    if (strcmp(arg, "range-offset") == 0) return CASE_RANGE_OFFSET;
    if (strcmp(arg, "range-refresh") == 0) return CASE_RANGE_REFRESH;
    return CASE_NONE;
}

static void scan_dyld(bool *apple_gl_loaded, int *xemtl_count) {
    uint32_t count = _dyld_image_count();
    *apple_gl_loaded = false;
    *xemtl_count = 0;
    for (uint32_t i = 0; i < count; i++) {
        const char *path = _dyld_get_image_name(i);
        if (!path) continue;
        const char *slash = strrchr(path, '/');
        const char *base = slash ? slash + 1 : path;
        if (strcmp(base, "AppleMetalOpenGLRenderer") == 0) *apple_gl_loaded = true;
        else if (strcmp(base, "XeMTLDriver") == 0) (*xemtl_count)++;
    }
}

static void emit_json(const char *name, bool ok, const char *stage, GLenum gl_err,
                      bool apple_gl, int xemtl_count) {
    printf("{\"case\":\"%s\",\"ok\":%s,\"stage\":\"%s\",\"gl_error\":%u,"
           "\"apple_gl_loaded\":%s,\"xemtl_count\":%d}\n",
           name, ok ? "true" : "false", stage, (unsigned int)gl_err,
           apple_gl ? "true" : "false", xemtl_count);
}

static GLenum drain_gl_error(void) {
    GLenum first = GL_NO_ERROR, err;
    while ((err = glGetError()) != GL_NO_ERROR) {
        if (first == GL_NO_ERROR) first = err;
    }
    return first;
}

static GLuint compile_shader(GLenum type, const char *src) {
    GLuint sh = glCreateShader(type);
    if (!sh) return 0;
    glShaderSource(sh, 1, &src, NULL);
    glCompileShader(sh);
    GLint ok = 0;
    glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        glDeleteShader(sh);
        return 0;
    }
    return sh;
}

/* glReadPixels returns rows bottom-to-top: y_bottom=0 is NDC y=-1. */
static bool pixel_is(const uint8_t *fb, int x, int y_bottom, bool expect_fg) {
    const uint8_t *p = fb + ((size_t)y_bottom * FB_W + (size_t)x) * 4u;
    if (expect_fg) return p[0] < 16 && p[1] > 239 && p[2] < 16 && p[3] > 239;
    return p[0] < 16 && p[1] < 16 && p[2] > 239 && p[3] > 239;
}

static bool check_rect(const uint8_t *fb, bool upper_right) {
    int in_x = upper_right ? 48 : 16, in_y = upper_right ? 48 : 16;
    int opp_x = upper_right ? 16 : 48, opp_y = upper_right ? 16 : 48;
    int flip_y = upper_right ? 16 : 48;
    return pixel_is(fb, in_x, in_y, true) &&
           pixel_is(fb, opp_x, opp_y, false) &&
           pixel_is(fb, in_x, flip_y, false);
}

int main(int argc, char **argv) {
    enum case_kind kind = (argc == 2) ? parse_case(argv[1]) : CASE_NONE;
    bool apple_gl = false, ctx_current = false, render_ok = false, ok = false;
    int xemtl_count = 0;
    const char *stage = "init";
    GLenum gl_err = GL_NO_ERROR;
    CGLPixelFormatObj pix = NULL;
    CGLContextObj ctx = NULL;
    GLuint vs = 0, fs = 0, prog = 0, tex = 0, fbo = 0, vao = 0, vbo = 0, ebo = 0;

    if (kind == CASE_NONE) {
        scan_dyld(&apple_gl, &xemtl_count);
        emit_json("invalid", false, "invalid_args", GL_NO_ERROR, apple_gl, xemtl_count);
        return 2;
    }

    const CGLPixelFormatAttribute attrs[] = {
        kCGLPFAOpenGLProfile, (CGLPixelFormatAttribute)kCGLOGLPVersion_3_2_Core,
        kCGLPFAAccelerated,
        kCGLPFAColorSize, (CGLPixelFormatAttribute)24,
        kCGLPFAAlphaSize, (CGLPixelFormatAttribute)8,
        (CGLPixelFormatAttribute)0
    };
    GLint npix = 0;
    if (CGLChoosePixelFormat(attrs, &pix, &npix) != kCGLNoError || !pix || npix <= 0) {
        stage = "cgl_pixel_format";
        goto cleanup;
    }
    if (CGLCreateContext(pix, NULL, &ctx) != kCGLNoError || !ctx) {
        stage = "cgl_context";
        goto cleanup;
    }
    if (CGLSetCurrentContext(ctx) != kCGLNoError) {
        stage = "cgl_make_current";
        goto cleanup;
    }
    ctx_current = true;

    static const char *vs_src =
        "#version 150 core\n"
        "in vec2 a_pos;\n"
        "void main(void){gl_Position=vec4(a_pos,0.0,1.0);}\n";
    static const char *fs_src =
        "#version 150 core\n"
        "out vec4 o_color;\n"
        "void main(void){o_color=vec4(0.0,1.0,0.0,1.0);}\n";
    vs = compile_shader(GL_VERTEX_SHADER, vs_src);
    fs = compile_shader(GL_FRAGMENT_SHADER, fs_src);
    if (!vs || !fs) { stage = "shader_compile"; gl_err = drain_gl_error(); goto cleanup; }

    prog = glCreateProgram();
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glBindAttribLocation(prog, 0, "a_pos");
    glBindFragDataLocation(prog, 0, "o_color");
    glLinkProgram(prog);
    GLint linked = 0;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (!linked) { stage = "program_link"; gl_err = drain_gl_error(); goto cleanup; }

    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, FB_W, FB_H, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glGenFramebuffers(1, &fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex, 0);
    glDrawBuffer(GL_COLOR_ATTACHMENT0);
    glReadBuffer(GL_COLOR_ATTACHMENT0);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        stage = "fbo_incomplete"; gl_err = drain_gl_error(); goto cleanup;
    }

    const bool use_offset = (kind == CASE_RANGE_OFFSET || kind == CASE_RANGE_REFRESH);
    const GLfloat verts_basic[20] = {
        -0.75f, -0.75f, -0.25f, -0.75f, -0.25f, -0.25f, -0.75f, -0.25f,
        0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f
    };
    const GLfloat verts_offset[20] = {
        -1.0f, -1.0f,  3.0f, -1.0f, -1.0f,  3.0f, -1.0f, -1.0f, /* sentinel 0..3 */
        -0.75f, -0.75f, -0.25f, -0.75f, -0.25f, -0.25f, -0.75f, -0.25f, /* rect A 4..7 */
        -1.0f, -1.0f,  3.0f,  3.0f /* sentinel 8..9 */
    };
    const GLushort idx_basic[12] = { 0, 1, 2, 0, 2, 3, 0, 0, 0, 0, 0, 0 };
    const GLushort idx_offset[12] = { 0, 1, 2, 0, 4, 5, 6, 4, 6, 7, 0, 1 };
    const GLenum usage = (kind == CASE_RANGE_REFRESH) ? GL_DYNAMIC_DRAW : GL_STATIC_DRAW;
    const uintptr_t ebo_off = 4u * sizeof(GLushort);

    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glGenBuffers(1, &vbo);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)sizeof(verts_offset),
                 use_offset ? verts_offset : verts_basic, usage);
    glEnableVertexAttribArray(0);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, (GLsizei)(2u * sizeof(GLfloat)), (const void *)0);
    glGenBuffers(1, &ebo);
    glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ebo);
    glBufferData(GL_ELEMENT_ARRAY_BUFFER, (GLsizeiptr)sizeof(idx_offset),
                 use_offset ? idx_offset : idx_basic, usage);

    glViewport(0, 0, FB_W, FB_H);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glClearColor(0.0f, 0.0f, 1.0f, 1.0f);
    glUseProgram(prog);
    glClear(GL_COLOR_BUFFER_BIT);

    if (kind == CASE_ELEMENTS) {
        glDrawElements(GL_TRIANGLES, 6, GL_UNSIGNED_SHORT, (const void *)0);
    } else if (kind == CASE_RANGE) {
        glDrawRangeElements(GL_TRIANGLES, 0, 3, 6, GL_UNSIGNED_SHORT, (const void *)0);
    } else {
        glDrawRangeElements(GL_TRIANGLES, 4, 7, 6, GL_UNSIGNED_SHORT, (const void *)ebo_off);
    }

    uint8_t fb1[FB_W * FB_H * 4], fb2[FB_W * FB_H * 4];
    glReadPixels(0, 0, FB_W, FB_H, GL_RGBA, GL_UNSIGNED_BYTE, fb1);
    if ((gl_err = drain_gl_error()) != GL_NO_ERROR) { stage = "gl_error"; goto cleanup; }
    if (!check_rect(fb1, false)) { stage = "pixel_check"; goto cleanup; }

    if (kind == CASE_RANGE_REFRESH) {
        const GLfloat rect_b[8] = { 0.25f, 0.25f, 0.75f, 0.25f, 0.75f, 0.75f, 0.25f, 0.75f };
        const GLushort idx_b[6] = { 6, 7, 8, 6, 8, 9 };
        glBufferSubData(GL_ARRAY_BUFFER, (GLintptr)(6u * 2u * sizeof(GLfloat)),
                        (GLsizeiptr)sizeof(rect_b), rect_b);
        glBufferSubData(GL_ELEMENT_ARRAY_BUFFER, (GLintptr)ebo_off,
                        (GLsizeiptr)sizeof(idx_b), idx_b);
        glClear(GL_COLOR_BUFFER_BIT);
        glDrawRangeElements(GL_TRIANGLES, 6, 9, 6, GL_UNSIGNED_SHORT, (const void *)ebo_off);
        glReadPixels(0, 0, FB_W, FB_H, GL_RGBA, GL_UNSIGNED_BYTE, fb2);
        if ((gl_err = drain_gl_error()) != GL_NO_ERROR) { stage = "gl_error"; goto cleanup; }
        if (!check_rect(fb2, true)) { stage = "refresh_pixel_check"; goto cleanup; }
        if (memcmp(fb1, fb2, sizeof(fb1)) == 0) { stage = "refresh_unchanged"; goto cleanup; }
    }
    render_ok = true;

cleanup:
    scan_dyld(&apple_gl, &xemtl_count);
    if (ctx_current) {
        if (fbo) glDeleteFramebuffers(1, &fbo);
        if (tex) glDeleteTextures(1, &tex);
        if (ebo) glDeleteBuffers(1, &ebo);
        if (vbo) glDeleteBuffers(1, &vbo);
        if (vao) glDeleteVertexArrays(1, &vao);
        if (prog) glDeleteProgram(prog);
        if (vs) glDeleteShader(vs);
        if (fs) glDeleteShader(fs);
        CGLSetCurrentContext(NULL);
    }
    if (ctx) CGLDestroyContext(ctx);
    if (pix) CGLDestroyPixelFormat(pix);

    if (render_ok) {
        stage = "done";
        ok = true;
    }
    emit_json(argv[1], ok, stage, gl_err, apple_gl, xemtl_count);
    return ok ? 0 : 1;
}
