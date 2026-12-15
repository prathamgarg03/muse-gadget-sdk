// Copyright (c) Meta Platforms, Inc. and affiliates.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
//
// Windows GATT peripheral for Muse Gadget setup (ble_server_windows.py).
//
// Built on first use by the C# compiler that ships with the .NET Framework in
// every Windows install, against the WinRT metadata in System32\WinMetadata:
// no SDK and no third-party packages. Written for that compiler (C# 5).
//
// It hosts the setup service (RX: write / write without response, TX: read /
// notify) with GattServiceProvider and talks to Python over stdin/stdout, one
// line per message:
//
//   stdout  READY                     the service is up, advertising requested
//           ADV <status> <error>      advertisement status changed
//           W <att_mtu> <base64>      the phone wrote to RX
//           M <att_mtu>               a client's ATT MTU changed
//           X                         the client disconnected
//           E <text>                  fatal error; the helper exits
//           L <text>                  log line
//   stdin   N <base64>                set TX's value and notify subscribers
//           D                         drop our hold on the client's session
//           S                         stop (so does closing stdin)

using System;
using System.Collections.Generic;
using System.Threading;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.Advertisement;
using Windows.Devices.Bluetooth.GenericAttributeProfile;
using Windows.Foundation;
using Windows.Storage.Streams;

static class MuseBleHelper
{
    static readonly object OutLock = new object();
    static readonly object StateLock = new object();
    static GattLocalCharacteristic Tx;
    static byte[] TxValue = new byte[0];
    static readonly Dictionary<string, GattSession> Sessions = new Dictionary<string, GattSession>();

    static void Emit(string line)
    {
        lock (OutLock)
        {
            Console.Out.Write(line + "\n");
            Console.Out.Flush();
        }
    }

    // Wait for a WinRT async operation without System.Runtime.WindowsRuntime's
    // awaiters, which need the SDK's union metadata to compile against.
    static T Wait<T>(IAsyncOperation<T> op)
    {
        while (op.Status == AsyncStatus.Started) Thread.Sleep(2);
        if (op.Status != AsyncStatus.Completed)
            throw new InvalidOperationException("WinRT operation " + op.Status + ": " + op.ErrorCode);
        return op.GetResults();
    }

    static IBuffer ToBuffer(byte[] data)
    {
        var writer = new DataWriter();
        writer.WriteBytes(data);
        return writer.DetachBuffer();
    }

    static byte[] FromBuffer(IBuffer buffer)
    {
        var data = new byte[buffer.Length];
        DataReader.FromBuffer(buffer).ReadBytes(data);
        return data;
    }

    static void Track(GattSession session)
    {
        if (session == null) return;
        string id = session.DeviceId.Id;
        lock (StateLock)
        {
            if (Sessions.ContainsKey(id)) return;
            Sessions[id] = session;
        }
        session.SessionStatusChanged += (s, e) =>
        {
            if (e.Status == GattSessionStatus.Closed)
            {
                bool ours;
                lock (StateLock) { ours = Sessions.Remove(s.DeviceId.Id); }
                if (ours) Emit("X");
            }
        };
        session.MaxPduSizeChanged += (s, e) => Emit("M " + s.MaxPduSize);
        Emit("L client " + id + " connected, ATT MTU " + session.MaxPduSize);
    }

    static int Main(string[] args)
    {
        try
        {
            return Run(args);
        }
        catch (Exception e)
        {
            Emit("E " + e.GetType().Name + ": " + e.Message.Replace("\r", " ").Replace("\n", " "));
            return 1;
        }
    }

    static int Run(string[] args)
    {
        Guid serviceUuid = new Guid(args[0]);
        Guid rxUuid = new Guid(args[1]);
        Guid txUuid = new Guid(args[2]);
        int manufacturerFlag = args.Length > 3 ? int.Parse(args[3]) : -1;

        BluetoothAdapter adapter = Wait(BluetoothAdapter.GetDefaultAsync());
        if (adapter == null) { Emit("E no Bluetooth adapter"); return 2; }
        if (!adapter.IsLowEnergySupported || !adapter.IsPeripheralRoleSupported)
        {
            Emit("E this Bluetooth adapter can't act as a Bluetooth LE peripheral");
            return 2;
        }

        GattServiceProviderResult created = Wait(GattServiceProvider.CreateAsync(serviceUuid));
        if (created.Error != BluetoothError.Success)
        {
            Emit("E creating the GATT service failed: " + created.Error);
            return 2;
        }
        GattServiceProvider provider = created.ServiceProvider;

        var rxParams = new GattLocalCharacteristicParameters();
        rxParams.CharacteristicProperties =
            GattCharacteristicProperties.Write | GattCharacteristicProperties.WriteWithoutResponse;
        rxParams.WriteProtectionLevel = GattProtectionLevel.Plain;
        GattLocalCharacteristicResult rxResult = Wait(provider.Service.CreateCharacteristicAsync(rxUuid, rxParams));
        if (rxResult.Error != BluetoothError.Success) { Emit("E RX characteristic: " + rxResult.Error); return 2; }

        var txParams = new GattLocalCharacteristicParameters();
        txParams.CharacteristicProperties = GattCharacteristicProperties.Read | GattCharacteristicProperties.Notify;
        txParams.ReadProtectionLevel = GattProtectionLevel.Plain;
        GattLocalCharacteristicResult txResult = Wait(provider.Service.CreateCharacteristicAsync(txUuid, txParams));
        if (txResult.Error != BluetoothError.Success) { Emit("E TX characteristic: " + txResult.Error); return 2; }
        Tx = txResult.Characteristic;

        rxResult.Characteristic.WriteRequested += (sender, e) =>
        {
            var deferral = e.GetDeferral();
            try
            {
                Track(e.Session);
                GattWriteRequest request = Wait(e.GetRequestAsync());
                byte[] value = FromBuffer(request.Value);
                if (request.Option == GattWriteOption.WriteWithResponse) request.Respond();
                Emit("W " + e.Session.MaxPduSize + " " + Convert.ToBase64String(value));
            }
            catch (Exception ex)
            {
                Emit("L write failed: " + ex.Message.Replace("\r", " ").Replace("\n", " "));
            }
            finally
            {
                deferral.Complete();
            }
        };

        Tx.ReadRequested += (sender, e) =>
        {
            var deferral = e.GetDeferral();
            try
            {
                Track(e.Session);
                GattReadRequest request = Wait(e.GetRequestAsync());
                byte[] value;
                lock (StateLock) { value = TxValue; }
                request.RespondWithValue(ToBuffer(value));
            }
            catch (Exception ex)
            {
                Emit("L read failed: " + ex.Message.Replace("\r", " ").Replace("\n", " "));
            }
            finally
            {
                deferral.Complete();
            }
        };

        Tx.SubscribedClientsChanged += (sender, o) =>
        {
            foreach (GattSubscribedClient client in sender.SubscribedClients)
            {
                Track(client.Session);
            }
            Emit("L " + sender.SubscribedClients.Count + " client(s) subscribed to TX");
        };

        provider.AdvertisementStatusChanged += (sender, e) =>
            Emit("ADV " + e.Status + " " + e.Error);

        var advertising = new GattServiceProviderAdvertisingParameters();
        advertising.IsConnectable = true;
        advertising.IsDiscoverable = true;
        provider.StartAdvertising(advertising);

        // Optional second, non-connectable advertisement carrying the Linux
        // client's manufacturer data (company 0xFFFF, the paired flag): the
        // GATT provider's own advertisement can't carry it.
        BluetoothLEAdvertisementPublisher publisher = null;
        if (manufacturerFlag >= 0)
        {
            var advertisement = new BluetoothLEAdvertisement();
            advertisement.ManufacturerData.Add(
                new BluetoothLEManufacturerData(0xFFFF, ToBuffer(new byte[] { (byte)manufacturerFlag })));
            publisher = new BluetoothLEAdvertisementPublisher(advertisement);
            publisher.Start();
        }

        Emit("READY");

        string line;
        while ((line = Console.In.ReadLine()) != null)
        {
            if (line == "S") break;
            if (line.StartsWith("N "))
            {
                byte[] value = Convert.FromBase64String(line.Substring(2));
                lock (StateLock) { TxValue = value; }
                try
                {
                    Wait(Tx.NotifyValueAsync(ToBuffer(value)));
                }
                catch (Exception ex)
                {
                    Emit("L notify failed: " + ex.Message.Replace("\r", " ").Replace("\n", " "));
                }
            }
            else if (line == "D")
            {
                // A GATT server can't end a link itself; dropping our session
                // objects lets Windows close it once the phone lets go too.
                List<GattSession> sessions;
                lock (StateLock)
                {
                    sessions = new List<GattSession>(Sessions.Values);
                    Sessions.Clear();
                }
                foreach (GattSession session in sessions) session.Dispose();
                if (sessions.Count > 0) Emit("X");
            }
        }

        if (publisher != null) publisher.Stop();
        provider.StopAdvertising();
        return 0;
    }
}
