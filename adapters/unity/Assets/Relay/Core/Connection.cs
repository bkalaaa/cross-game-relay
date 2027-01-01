using System;
using System.IO;
using System.Net.Sockets;

namespace Relay
{
    /// <summary>The connection to the host: uint32 length, JSON, then the raw planes (protocol section 4).</summary>
    public sealed class Connection : IDisposable
    {
        public const int MaxControlMessage = 1048576;

        readonly Socket socket;
        byte[] incoming = new byte[16384];
        int start, count;  // The unread part of `incoming`.
        byte[] header = new byte[4096];

        public Connection(Socket socket)
        {
            this.socket = socket;
            socket.NoDelay = true;
        }

        public static Connection Open(string host, int port)
        {
            var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try
            {
                socket.Connect(host, port);
                return new Connection(socket);
            }
            catch
            {
                socket.Dispose();
                throw;
            }
        }

        /// <summary>
        /// Wait for one message, at most <paramref name="waitMs"/> without any data (-1: for ever).
        /// Returns false if none is complete by then. Throws EndOfStreamException if the host is gone.
        /// </summary>
        public bool TryReceive(int waitMs, out JsonReader message)
        {
            while (true)
            {
                int need = 4;
                if (count >= 4)
                {
                    uint length = BitConverter.ToUInt32(incoming, start);
                    if (length == 0 || length > MaxControlMessage)
                        throw new InvalidDataException("The host sent a message of " + length + " bytes");
                    need = 4 + (int)length;
                    if (count >= need)
                    {
                        message = new JsonReader(incoming, start + 4, (int)length);
                        start += need;
                        count -= need;
                        return true;
                    }
                }
                MakeRoom(need);
                if (!socket.Poll(waitMs < 0 ? -1 : waitMs * 1000, SelectMode.SelectRead))
                {
                    message = default;
                    return false;
                }
                int read = socket.Receive(incoming, start + count, incoming.Length - start - count, SocketFlags.None);
                if (read == 0) throw new EndOfStreamException("The host closed the connection");
                count += read;
            }
        }

        /// <summary>Send a message and the first <paramref name="planeBytes"/> bytes of its planes.</summary>
        public void Send(JsonWriter json, byte[] planes = null, int planeBytes = 0)
        {
            int size = 4 + json.Length;
            if (header.Length < size) header = new byte[size * 2];
            for (int i = 0; i < 4; i++) header[i] = (byte)(json.Length >> (8 * i));
            Buffer.BlockCopy(json.Data, 0, header, 4, json.Length);
            SendAll(header, size);
            if (planeBytes > 0) SendAll(planes, planeBytes);
        }

        void SendAll(byte[] data, int size)
        {
            for (int sent = 0; sent < size;)
                sent += socket.Send(data, sent, size - sent, SocketFlags.None);
        }

        public void Dispose() { socket.Dispose(); }

        void MakeRoom(int need)
        {
            if (start > 0)
            {
                Buffer.BlockCopy(incoming, start, incoming, 0, count);
                start = 0;
            }
            if (incoming.Length < need) Array.Resize(ref incoming, need);
        }
    }
}
