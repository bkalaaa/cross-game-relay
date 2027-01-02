// The colours of the evening sky, as they go to the screen (sRGB-encoded). Directions are in Unity's axes.
#ifndef RELAY_DUSK_INCLUDED
#define RELAY_DUSK_INCLUDED

static const float3 SunDirection = float3(0.2404, 0.1301, -0.9619);  // Low, at the far end of the avenue.

float3 Dusk(float3 direction)
{
    float up = direction.y;
    float toSun = dot(direction, SunDirection);
    float3 horizon = float3(0.93, 0.50, 0.37) * lerp(0.5, 1.0, toSun * 0.5 + 0.5);
    float3 color = lerp(horizon, float3(0.40, 0.23, 0.45), smoothstep(0.0, 0.24, up));
    color = lerp(color, float3(0.07, 0.06, 0.17), smoothstep(0.15, 0.8, up));
    color *= lerp(1.0, 0.3, saturate(-up * 6.0));
    float glow = pow(saturate(toSun), 24.0) * 0.3 + smoothstep(0.9968, 0.9978, toSun) * 0.6;
    return saturate(color + float3(1.0, 0.72, 0.45) * glow);
}

#endif
