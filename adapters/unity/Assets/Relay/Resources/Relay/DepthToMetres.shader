// Turns the camera's depth buffer into metres along the direction of view; see ViewMath.DepthToMetres.
Shader "Relay/DepthToMetres"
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

            Texture2D<float> _Source;
            float4 _Decode;
            float _Far;

            float4 Vertex(float4 vertex : POSITION) : SV_POSITION { return UnityObjectToClipPos(vertex); }

            float Fragment(float4 position : SV_POSITION) : SV_Target
            {
                float depth = _Source.Load(int3(position.xy, 0));
                if (depth <= 0.0) return _Far;  // Nothing was drawn here: the far plane is 0 (reversed depth).
                uint width, height;
                _Source.GetDimensions(width, height);
                // From -1 to 1, where the first row of a Direct3D target is the top of clip space.
                float2 at = position.xy / float2(width, height) * 2.0 - 1.0;
                #if defined(UNITY_UV_STARTS_AT_TOP)
                    at.y = -at.y;
                #endif
                return clamp(_Decode.x / (depth + _Decode.y + dot(_Decode.zw, at)), 1e-6, _Far);
            }
            ENDCG
        }
    }
}
