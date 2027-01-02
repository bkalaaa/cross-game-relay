using System;
using System.Buffers.Text;
using System.Text;

namespace Relay
{
    /// <summary>Reads one JSON text from a byte array without allocating, except for strings that are kept.</summary>
    public struct JsonReader
    {
        readonly byte[] data;
        readonly int end;
        int at;
        int keyStart, keyLength;

        public JsonReader(byte[] data, int start, int length)
        {
            this.data = data;
            at = start;
            end = start + length;
            keyStart = keyLength = 0;
        }

        /// <summary>Call once at the start of an object; then NextKey until it returns false.</summary>
        public void BeginObject() { Expect((byte)'{'); }

        /// <summary>Call once at the start of an array; then NextItem until it returns false.</summary>
        public void BeginArray() { Expect((byte)'['); }

        public bool NextKey()
        {
            if (!NextItem((byte)'}')) return false;
            (keyStart, keyLength) = StringBounds();
            Expect((byte)':');
            return true;
        }

        public bool NextItem() { return NextItem((byte)']'); }

        /// <summary>Compare the key that NextKey read. Names of the protocol are plain ASCII without escapes.</summary>
        public bool KeyIs(string name) { return Same(keyStart, keyLength, name); }

        public bool IsNull() { return Peek() == 'n'; }

        public double ReadDouble()
        {
            Peek();
            if (!Utf8Parser.TryParse(new ReadOnlySpan<byte>(data, at, end - at), out double value, out int used))
                throw Bad("a number");
            at += used;
            return value;
        }

        /// <summary>Read a whole number exactly. Fence values can be larger than a double can hold.</summary>
        public ulong ReadUlong()
        {
            Peek();
            if (!Utf8Parser.TryParse(new ReadOnlySpan<byte>(data, at, end - at), out ulong value, out int used))
                throw Bad("a whole number");
            at += used;
            if (at < end && (data[at] == '.' || data[at] == 'e' || data[at] == 'E')) throw Bad("a whole number");
            return value;
        }

        public bool ReadBool()
        {
            if (Peek() == 't') { Literal("true"); return true; }
            Literal("false");
            return false;
        }

        /// <summary>Read a string. If it is one of the known ones, return that one and allocate nothing.</summary>
        public string ReadString(string known = null, string alsoKnown = null)
        {
            (int start, int length) = StringBounds();
            if (known != null && Same(start, length, known)) return known;
            if (alsoKnown != null && Same(start, length, alsoKnown)) return alsoKnown;
            string text = Encoding.UTF8.GetString(data, start, length);
            return text.IndexOf('\\') < 0 ? text : Unescape(text);
        }

        /// <summary>Skip any value: this is how unknown fields are ignored.</summary>
        public void Skip()
        {
            switch (Peek())
            {
                case (byte)'"': StringBounds(); break;
                case (byte)'t': Literal("true"); break;
                case (byte)'f': Literal("false"); break;
                case (byte)'n': Literal("null"); break;
                case (byte)'{':
                case (byte)'[': SkipNested(); break;
                default: ReadDouble(); break;
            }
        }

        void SkipNested()
        {
            // A counter instead of recursion, so that deep nesting cannot exhaust the stack.
            int depth = 0;
            do
            {
                byte c = Peek();
                if (c == '"') { StringBounds(); continue; }
                if (c == '{' || c == '[') depth++;
                else if (c == '}' || c == ']') depth--;
                at++;
            } while (depth > 0);
        }

        bool NextItem(byte close)
        {
            byte c = Peek();
            if (c == close) { at++; return false; }
            if (c == ',') at++;
            return true;
        }

        void Literal(string word)
        {
            if (!Same(at, Math.Min(word.Length, end - at), word)) throw Bad(word);
            at += word.Length;
        }

        (int, int) StringBounds()
        {
            Expect((byte)'"');
            int start = at;
            while (at < end && data[at] != '"') at += data[at] == '\\' ? 2 : 1;
            if (at >= end) throw Bad("the end of a string");
            return (start, at++ - start);
        }

        void Expect(byte wanted)
        {
            if (Peek() != wanted) throw Bad("'" + (char)wanted + "'");
            at++;
        }

        byte Peek()
        {
            while (at < end && (data[at] == ' ' || data[at] == '\n' || data[at] == '\r' || data[at] == '\t')) at++;
            if (at >= end) throw Bad("more text");
            return data[at];
        }

        bool Same(int start, int length, string text)
        {
            if (length != text.Length) return false;
            for (int i = 0; i < length; i++)
                if (data[start + i] != text[i]) return false;
            return true;
        }

        FormatException Bad(string wanted) { return new FormatException("JSON: expected " + wanted + " at byte " + at); }

        static string Unescape(string text)
        {
            var result = new StringBuilder(text.Length);
            for (int i = 0; i < text.Length; i++)
            {
                if (text[i] != '\\') { result.Append(text[i]); continue; }
                char c = text[++i];
                switch (c)
                {
                    case 'n': result.Append('\n'); break;
                    case 't': result.Append('\t'); break;
                    case 'r': result.Append('\r'); break;
                    case 'b': result.Append('\b'); break;
                    case 'f': result.Append('\f'); break;
                    case 'u':
                        if (i + 4 >= text.Length) throw new FormatException("JSON: short \\u escape");
                        result.Append((char)Convert.ToUInt16(text.Substring(i + 1, 4), 16));
                        i += 4;
                        break;
                    default: result.Append(c); break;
                }
            }
            return result.ToString();
        }
    }

    /// <summary>Writes one JSON text into a reusable buffer. Commas and escapes are handled here.</summary>
    public sealed class JsonWriter
    {
        byte[] data = new byte[4096];
        bool comma;

        public byte[] Data { get { return data; } }
        public int Length { get; private set; }

        public JsonWriter Clear() { Length = 0; comma = false; return this; }

        public JsonWriter Begin(char bracket) { Separate(); Raw((byte)bracket); comma = false; return this; }

        public JsonWriter End(char bracket) { Raw((byte)bracket); comma = true; return this; }

        public JsonWriter Key(string name) { Value(name); Raw((byte)':'); comma = false; return this; }

        public JsonWriter Value(string text)
        {
            Separate();
            Raw((byte)'"');
            foreach (char c in text)
            {
                if (c == '"' || c == '\\') { Raw((byte)'\\'); Raw((byte)c); }
                else if (c >= ' ' && c < 127) Raw((byte)c);
                else Escape(c);
            }
            Raw((byte)'"');
            return this;
        }

        public JsonWriter Value(bool value)
        {
            Separate();
            foreach (char c in value ? "true" : "false") Raw((byte)c);
            return this;
        }

        public JsonWriter Value(long value)
        {
            Separate();
            Room(32);
            Utf8Formatter.TryFormat(value, new Span<byte>(data, Length, data.Length - Length), out int used);
            Length += used;
            return this;
        }

        public JsonWriter Value(ulong value)
        {
            Separate();
            Room(32);
            Utf8Formatter.TryFormat(value, new Span<byte>(data, Length, data.Length - Length), out int used);
            Length += used;
            return this;
        }

        public JsonWriter Value(double value)
        {
            if (double.IsNaN(value) || double.IsInfinity(value)) throw new ArgumentException("JSON has no " + value);
            Separate();
            Room(64);
            Utf8Formatter.TryFormat(value, new Span<byte>(data, Length, data.Length - Length), out int used);
            Length += used;
            return this;
        }

        public JsonWriter Strings(params string[] values)
        {
            Begin('[');
            foreach (string value in values) Value(value);
            return End(']');
        }

        void Separate() { if (comma) Raw((byte)','); comma = true; }

        void Escape(char c)
        {
            const string hex = "0123456789abcdef";
            Raw((byte)'\\');
            Raw((byte)'u');
            for (int shift = 12; shift >= 0; shift -= 4) Raw((byte)hex[(c >> shift) & 15]);
        }

        void Raw(byte value) { Room(1); data[Length++] = value; }

        void Room(int count) { if (Length + count > data.Length) Array.Resize(ref data, data.Length * 2); }
    }
}
