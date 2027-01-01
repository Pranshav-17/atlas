// Land drawn as a contour map: it rises out of the water when ATLAS listens, and a voice pushes up its hills.
// One text for both: the phone (Android's AGSL) and the laptop's window (WebGL). So only what both know: no dFdx, no varying.
uniform vec2 size;   // of the picture, in pixels
uniform float unit;  // pixels in one dp
uniform float time;
uniform float rise;  // 0 = all under water, 1 = there
uniform float voice; // 0..1, how loud
uniform float turn;  // 0..1, thinking: two hills walk around each other
uniform float sink;  // 0..1, trouble: the hill becomes a hollow
uniform float isle;  // 0 = land up to the lower edge, 1 = an island with water all around
uniform vec3 deep;
uniform vec3 mid;
uniform vec3 high;
uniform vec3 ink;    // the lines
uniform vec3 glow;   // the lines where the voice is

vec2 slope(vec2 p) {
    vec3 q = fract(vec3(p.x, p.y, p.x) * vec3(.1031, .1030, .0973));
    q += dot(q, q.yzx + 33.33);
    return fract((q.xx + q.yz) * q.zy) * 2. - 1.;
}

float bumps(vec2 p) {
    vec2 i = floor(p), f = p - i, u = f * f * f * (f * (f * 6. - 15.) + 10.);
    return mix(mix(dot(slope(i), f), dot(slope(i + vec2(1., 0.)), f - vec2(1., 0.)), u.x),
               mix(dot(slope(i + vec2(0., 1.)), f - vec2(0., 1.)), dot(slope(i + vec2(1., 1.)), f - vec2(1., 1.)), u.x), u.y);
}

float hill(vec2 p, float wide) { return exp(-dot(p, p) / (wide * wide)); }

// What counts as 1: the width, or less on a screen that lies on its side.
float one() { return min(size.x, size.y * .9); }

// How high the land is at p, in contour lines: 0 = the shore.
float land(vec2 p) {
    float tall = size.y / one();
    vec2 at = vec2(.5 * size.x / one(), mix(.40 * tall, .5 * tall, isle)), q = p - at;
    q.y *= 1.12;
    vec2 way = vec2(cos(time * 1.5), sin(time * 1.5)) * .15 * turn;
    float h = bumps(p * 2.6 + vec2(time * .045, -time * .03)) * 4.6 + bumps(p * 5.4 - vec2(time * .03, time * .05)) * 1.3;
    float up = mix(5. + voice * 8., -6., sink);
    h += up * mix(hill(q, .235 + voice * .05), 1.25 * hill(q - way, .13) + .95 * hill(q + way, .11), turn);
    h += voice * 3.6 * (hill(p - at - vec2(-.36, .10), .14) + hill(p - at - vec2(.37, .03), .15));
    float shore = mix(2.6 - 7.5 * pow(max(0., 1. - p.y / (.34 * tall)), 2.), 3.4 - 26. * pow(length(p - at), 2.4), isle);
    return h + shore - (1. - rise) * 16.;
}

vec4 draw(vec2 px) {
    vec2 p = px / one();
    float e = 1. / one(), h = land(p);
    vec2 g = vec2(land(p + vec2(e, 0.)) - h, land(p + vec2(0., e)) - h);  // steepness, in lines a pixel
    float steep = max(length(g), 1e-5);
    float tall = size.y / one(), quiet = (1. - isle) * smoothstep(.56 * tall, .70 * tall, p.y);  // the words stand there

    float n = floor(h + .5), away = abs(h - n) / steep;  // pixels to the nearest line
    float main_ = step(mod(n + .5, 5.), 1.), wide = mix(.6, 1.1, main_) * unit;
    float line = (1. - smoothstep(wide - .5, wide + .7, away)) * mix(.5, .95, main_) * (1. - smoothstep(.12, .4, steep * unit));

    float floor_ = floor(h), t = clamp((floor_ + 1.) / 16., 0., 1.);
    vec3 col = t < .5 ? mix(deep, mid, t * 2.) : mix(mid, high, t * 2. - 1.);
    float slant = min(1., steep * unit * 9.), lit = dot(g / steep, vec2(.55, .83)) * slant;  // light from the upper left
    float edge = (h - floor_);
    col *= 1. + .16 * lit;
    col *= 1. - .34 * smoothstep(.45, 1., edge) * smoothstep(-.1, .9, -lit) * (1. - .7 * quiet);  // the shadow of the next layer up
    float warm = clamp(voice * 1.3, 0., 1.) * smoothstep(3., 9., h);
    col = mix(col, mix(ink, glow, warm), line * mix(1., .22, quiet));

    float cover = smoothstep(-.5, .5, h / steep);
    float far = mix(smoothstep(0., .14 * tall, p.y), 1. - smoothstep(.40, .5, length(p - .5 * size / one())), isle);
    float shade = .42 * exp(-max(0., -h) * .55) * far;  // the land's shadow on the water
    float ring = 0.;
    if (h < 0. && h > -4.5) ring = (1. - smoothstep(wide * .8 - .5, wide * .8 + .7, away)) * (1. + h / 4.5) * .55 * step(.5, -n) * far;
    vec4 water = vec4(ink * ring, ring + shade * (1. - ring));
    return mix(water, vec4(col, 1.), cover);
}
