// Packs the colours as RGB8 without gaps: texel i of the target holds bytes 4i to 4i + 3 of the picture, so the
// bytes that come back from the GPU are the ones that the protocol wants.
Shader "Relay/PackColor"
{
    SubShader
    {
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

            Texture2D<float4> _Source;

            float4 Vertex(float4 vertex : POSITION) : SV_POSITION { return UnityObjectToClipPos(vertex); }

            float4 Fragment(float4 position : SV_POSITION) : SV_Target
            {
                uint width, height;
                _Source.GetDimensions(width, height);
                uint4 bytes = (uint(position.y) * width + uint(position.x)) * 4 + uint4(0, 1, 2, 3);
                uint4 pixels = bytes / 3;
                uint4 channels = bytes - pixels * 3;
                float4 result;
                [unroll] for (int i = 0; i < 4; i++)
                {
                    float3 rgb = _Source.Load(int3(pixels[i] % width, pixels[i] / width, 0)).rgb;
                    result[i] = channels[i] == 0 ? rgb.r : channels[i] == 1 ? rgb.g : rgb.b;
                }
                return result;
            }
            ENDCG
        }
    }
}
