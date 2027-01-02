// Every solid thing in Vespera: vertex colours with the light of a low sun, and haze in the distance.
// Light and haze depend on places in the world only, never on the direction of view, and the result is written
// as it goes to the screen, so the target must not convert it again.
Shader "Relay/Surface"
{
    Properties
    {
        _Fog ("Haze", Float) = 1
    }
    SubShader
    {
        Tags { "RenderType" = "Opaque" "Queue" = "Geometry" }
        Pass
        {
            Cull Off  // All shapes are closed, so this changes nothing but the inside of a clipped one.
            CGPROGRAM
            #pragma target 4.0
            #pragma vertex Vertex
            #pragma fragment Fragment
            #include "UnityCG.cginc"
            #include "Dusk.cginc"

            float _Fog;

            struct Input
            {
                float4 vertex : POSITION;
                float3 normal : NORMAL;
                float4 color : COLOR;
            };

            struct Varyings
            {
                float4 position : SV_POSITION;
                float3 world : TEXCOORD0;
                float3 normal : TEXCOORD1;
                float4 color : COLOR0;
            };

            Varyings Vertex(Input v)
            {
                Varyings o;
                o.position = UnityObjectToClipPos(v.vertex);
                o.world = mul(unity_ObjectToWorld, float4(v.vertex.xyz, 1.0)).xyz;
                o.normal = UnityObjectToWorldNormal(v.normal);
                o.color = v.color;
                return o;
            }

            float4 Fragment(Varyings i) : SV_Target
            {
                if (i.color.a > 0.5) return float4(i.color.rgb, 1.0);  // Glowing: exactly this colour.
                float3 n = normalize(i.normal);
                float3 light = lerp(float3(0.34, 0.24, 0.34), float3(0.62, 0.56, 0.95), n.y * 0.5 + 0.5)
                    + float3(1.9, 1.05, 0.62) * saturate(dot(n, SunDirection));
                float3 shown = pow(saturate(pow(i.color.rgb, 2.2) * light), 1.0 / 2.2);
                float3 away = i.world - _WorldSpaceCameraPos;
                float reach = length(away);
                float haze = _Fog * (1.0 - exp(-reach * reach * 0.0011));
                away.y = 0.0;
                shown = lerp(shown, Dusk(normalize(away + float3(0.0, 0.0001, 0.0))), haze);
                return float4(shown, 1.0);
            }
            ENDCG
        }
    }
}
