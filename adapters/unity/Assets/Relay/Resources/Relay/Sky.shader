// The sky, as a rectangle at the far plane. Its depth is set by hand, so no clip plane can remove it.
Shader "Relay/Sky"
{
    Properties
    {
        _Flat ("Uniform blue, for the scene variant exit_wall", Float) = 0
    }
    SubShader
    {
        // The corners are in view space already, so Unity must not move them into world space (batching).
        Tags { "Queue" = "Background" "RenderType" = "Background" "DisableBatching" = "True" }
        Pass
        {
            Cull Off
            ZWrite Off
            ZTest Always
            CGPROGRAM
            #pragma target 4.0
            #pragma vertex Vertex
            #pragma fragment Fragment
            #include "UnityCG.cginc"
            #include "Dusk.cginc"

            float _Flat;

            struct Varyings
            {
                float4 position : SV_POSITION;
                float3 direction : TEXCOORD0;
            };

            Varyings Vertex(float4 vertex : POSITION)
            {
                Varyings o;
                o.position = mul(UNITY_MATRIX_P, float4(vertex.xyz, 1.0));
                #if defined(UNITY_REVERSED_Z)
                    o.position.z = 0.0;
                #else
                    o.position.z = o.position.w;
                #endif
                o.direction = mul(vertex.xyz, (float3x3)UNITY_MATRIX_V);  // The inverse rotation.
                return o;
            }

            float4 Fragment(Varyings i) : SV_Target
            {
                return float4(_Flat > 0.5 ? float3(0.0, 0.0, 1.0) : Dusk(normalize(i.direction)), 1.0);
            }
            ENDCG
        }
    }
}
