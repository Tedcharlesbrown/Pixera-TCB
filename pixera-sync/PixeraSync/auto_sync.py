import json
import websocket
import threading
import time
import os
import shutil
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

class FileWatcher(FileSystemEventHandler):
    """
    File system watcher for monitoring local .lua file changes.
    
    Monitors the modules folder for file modifications and automatically
    uploads changed files to Pixera. Includes debouncing to prevent
    duplicate uploads from rapid file operations.
    """
    
    def __init__(self, client):
        """
        Initialize the file watcher.
        
        Args:
            client: PixeraWebSocketClient instance for uploading files
        """
        self.client = client
        self.last_modified = {}  # Track last modification time for debouncing
    
    def on_modified(self, event):
        """
        Handle file modification events.
        
        Args:
            event: FileSystemEvent containing information about the file change
        """
        # Only process .lua files, ignore directories
        if event.is_directory or not event.src_path.endswith('.lua'):
            return
        
        # Extract function name from file path
        # Convert: modules/ModuleName/FunctionName.lua -> ModuleName.FunctionName
        rel_path = os.path.relpath(event.src_path, self.client.module_folder)
        function_name = rel_path.replace('.lua', '').replace(os.sep, '.')
        
        # Debounce rapid file changes (1 second window)
        current_time = time.time()
        if event.src_path in self.last_modified:
            if current_time - self.last_modified[event.src_path] < 1.0:
                return
        
        self.last_modified[event.src_path] = current_time
        
        print(f"📝 Local file changed: {function_name}")
        
        # Upload to Pixera
        try:
            self.client.upload_function(function_name, event.src_path)
            print(f"✅ Uploaded {function_name} to Pixera")
        except Exception as e:
            print(f"❌ Failed to upload {function_name}: {e}")

class PixeraControlSync:
    """
    WebSocket client for communicating with Pixera server.
    
    Handles bidirectional synchronization between Pixera functions and local files.
    Manages WebSocket connections, file watching, and sync operations.
    """
    
    IGNORED_MODULES = [
    'Pixera', 'DirectCallbackBank', 'InternalScripting', 'Playground',
    'Utils.Access', 'Utils.Ads', 'Utils.Driver', 'Utils.Filesystem', 
    'Utils.IoCore', 'Utils.Knx', 'Utils.Logger', 'Utils.Loupedeck', 
    'Utils.Midi', 'Utils.Mqtt', 'Utils.Network', 'Utils.NetworkExtension',
    'Utils.Protocols.BlackTrax', 'Utils.Protocols.DirectNetwork', 
    'Utils.Protocols.FreeD', 'Utils.Protocols.Keyboard', 'Utils.Protocols.MoSys',
    'Utils.Protocols.Mouse', 'Utils.Protocols.NatNet', 'Utils.Protocols.PHIDGETS',
    'Utils.Protocols.PSN', 'Utils.Protocols.StagePrecision', 'Utils.Protocols.Stype',
    'Utils.Protocols.Tcd', 'Utils.Protocols.Trackmen', 'Utils.Protocols.Vicon',
    'Utils.Protocols.WDGADirect', 'Utils.Scheduler', 'Utils.Serial', 
    'Utils.Settings', 'Utils.System', 'Utils.Timer', 'pixc'
    ]
    
    IGNORED_FUNCTIONS = [
    'Utility', 'setProperty', 'getProperty', 'getPropertyLegacy', 
    'getPropertyNames', 'testDapi', 'postToDapi', 'setUserData', 
    'getUserData', 'dynamicRebuild', 'dynamicRebuildFromDescriptions'
    ]
    
    def __init__(self, ip_address="127.0.0.1", port=1338, module_folder="Modules"):
        """
        Initialize the Pixera WebSocket client.
        
        Args:
            ip_address: Pixera server IP address
            port: Pixera server port
            module_folder: Local folder for storing modules
        """
        self.ip_address = ip_address
        self.port = port
        self.ws_uri = f"ws://{ip_address}:{port}/ws_avio"
        self.module_folder = module_folder
        self.auto_delete = True
        self.download_only = False
        
        # WebSocket connection state
        self.ws = None
        self.response = None
        self.response_received = threading.Event()
        self.sequence_counter = 100
        
        # Sync and file watching state
        self.sync_queue = []
        self.sync_thread = None
        self.file_observer = None

        self.ignored_modules = PixeraControlSync.IGNORED_MODULES
        self.ignored_functions = PixeraControlSync.IGNORED_FUNCTIONS

    def sync(self, auto_delete=True, download_only=False, ignored_modules=None, ignored_functions=None):
        """
        Main sync method that establishes connection and starts monitoring.
        """
        self.auto_delete = auto_delete
        self.download_only = download_only
        
        if ignored_modules is not None:
            for module in ignored_modules:
                if module not in self.ignored_modules:
                    self.ignored_modules.append(module)
                    
        if ignored_functions is not None:
            for function in ignored_functions:
                if function not in self.ignored_functions:
                    self.ignored_functions.append(function)
        
        if self.connect():
            if self.download_only:
                print("-" * 10)
                print("Downloading Modules and Exiting")
                self.auto_delete = True
                self.download_modules()
                exit()
            else:
                print("-" * 10)
                print("Downloading Modules and Starting Watch")
                self.download_modules()
                self.watch_files()
        else:
            print("❌ Failed to connect to Pixera server")
            return
            
        print("🔄 Sync Active!")
        print("Press Ctrl+C to stop")
        
        # Keep the connection alive and listen for notifications
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n🛑 Stopping...")
        
        self.disconnect()
        
    def on_message(self, ws, message):
        """
        Handle incoming WebSocket messages.
        
        Args:
            ws: WebSocket connection
            message: Raw message string from WebSocket
        """
        try:
            data = json.loads(message)
            
            # Route messages based on type
            if data.get('type') == 'webNotification':
                self.handle_web_notification(data)
            else:
                # Handle regular response messages
                self.response = data
                self.response_received.set()
                
        except json.JSONDecodeError as e:
            print(f"❌ Failed to parse WebSocket message: {e}")
            print(f"Raw message: {message}")
    
    def handle_web_notification(self, notification):
        """
        Handle webNotification messages from Pixera.
        
        Args:
            notification: Notification data from Pixera
        """
        action = notification.get('data', {}).get('action')
        path = notification.get('data', {}).get('path')
        
        # Create a unique key for deduplication
        notification_key = f"{action}:{path}"
        
        # Check if we've already processed this notification recently
        current_time = time.time()
        if hasattr(self, 'processed_notifications'):
            if notification_key in self.processed_notifications:
                last_time = self.processed_notifications[notification_key]
                if current_time - last_time < 1.0:
                    return
        else:
            self.processed_notifications = {}
        
        # Mark this notification as processed
        self.processed_notifications[notification_key] = current_time
        
        # Handle different notification types
        if action == 'refreshApis':
            return  # Ignore API refresh notifications
        elif action == 'funcBodyStateSet' and path:
            print(f"📥 Received function update: {path}")
            self.sync_function_from_pixera(path)
        else:
            print(f"📨 Received notification: {action} for {path}")
    
    def on_error(self, ws, error):
        """Handle WebSocket errors."""
        print(f"❌ WebSocket error: {error}")
    
    def on_close(self, ws, close_status_code, close_msg):
        """Handle WebSocket connection close."""
        print("🔌 WebSocket connection closed")
    
    def on_open(self, ws):
        """Handle WebSocket connection open."""
        print("🔗 WebSocket connected to Pixera")
    
    def connect(self):
        """
        Establish WebSocket connection to Pixera server.
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        try:
            self.ws = websocket.WebSocketApp(
                self.ws_uri,
                header=[
                    "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
                ],
                subprotocols=["ws_avio"],
                on_open=self.on_open,
                on_message=self.on_message,
                on_error=self.on_error,
                on_close=self.on_close
            )
            
            # Run WebSocket in a separate thread
            self.ws_thread = threading.Thread(target=self.ws.run_forever)
            self.ws_thread.daemon = True
            self.ws_thread.start()
            
            # Wait for connection to establish
            time.sleep(1)
            return True
            
        except Exception as e:
            print(f"❌ Failed to connect to Pixera: {e}")
            return False
        
    def send_webNotification(self, action, path):
        """
        Send a webNotification to Pixera.
        
        Args:
            action: Notification action (e.g., 'funcBodyStateSet')
            path: Function path for the notification
        """
        notification = {
            "type": "webNotification",
            "sequence": 0,
            "data": {"action": action, "path": path}
        }
        
        if self.ws:
            self.ws.send(json.dumps(notification))
        else:
            print("❌ WebSocket not connected")
    
    def sync_function_from_pixera(self, function_path):
        """
        Queue a function for sync from Pixera to local.
        
        Args:
            function_path: Full path of the function to sync
        """
        # Add to sync queue to avoid blocking the notification handler
        self.sync_queue.append(function_path)
        
        # Start sync thread if not already running
        if not self.sync_thread or not self.sync_thread.is_alive():
            self.sync_thread = threading.Thread(target=self._process_sync_queue)
            self.sync_thread.daemon = True
            self.sync_thread.start()
    
    def _process_sync_queue(self):
        """
        Process sync queue in separate thread.
        
        Downloads function bodies from Pixera and saves them locally.
        Runs in a separate thread to avoid blocking notification handling.
        """
        while self.sync_queue:
            function_path = self.sync_queue.pop(0)
            try:
                # Use a separate request with different sequence
                self.sequence_counter += 1
                request = {
                    "type": "Request",
                    "sequence": self.sequence_counter,
                    "address": "Pixera.WebViews.getFuncBodyState",
                    "params": [function_path]
                }
                
                # Reset response tracking
                self.response = None
                self.response_received.clear()
                
                # Send request
                self.ws.send(json.dumps(request))
                
                # Wait for response
                if self.response_received.wait(timeout=5):
                    if self.response and 'result' in self.response:
                        function_body = json.loads(self.response['result'][0])['body']
                        file_path = self.save_function(function_path, function_body, self.module_folder)
                        print(f"✅ Synced {function_path} to {file_path}")
                    else:
                        print(f"❌ Failed to get function body for {function_path}")
                else:
                    print(f"⏰ Timeout getting function body for {function_path}")
                    
            except Exception as e:
                print(f"❌ Error syncing {function_path}: {e}")
    
    def send_request(self, address, params=None):
        """
        Send a request to Pixera and return the response.
        
        Args:
            address: API address to call
            params: Parameters for the API call
            
        Returns:
            dict: Response from Pixera, or None if failed
        """
        if not self.ws:
            print("❌ WebSocket not connected")
            return None
        
        if params is None:
            params = []
        
        request = {
            "type": "Request",
            "sequence": 100,
            "address": address,
            "params": params
        }
        
        # Reset response tracking
        self.response = None
        self.response_received.clear()
        
        # Send request
        self.ws.send(json.dumps(request))
        
        # Wait for response (timeout after 10 seconds)
        if self.response_received.wait(timeout=10):
            return self.response
        else:
            print("⏰ Timeout waiting for response")
            return None
    
    def watch_files(self):
        """Start watching the modules folder for file changes"""
        if not os.path.exists(self.module_folder):
            os.makedirs(self.module_folder)
        
        self.file_observer = Observer()
        event_handler = FileWatcher(self)
        self.file_observer.schedule(event_handler, self.module_folder, recursive=True)
        self.file_observer.start()
        print("-" * 10)
        print(f"Watching {self.module_folder} folder for file changes...")
    
    def stop_file_watching(self):
        """Stop watching the modules folder"""
        if self.file_observer:
            self.file_observer.stop()
            self.file_observer.join()
            print("-" * 10)
            print(f"Stopped watching {self.module_folder} folder")
    
    def disconnect(self):
        """Close WebSocket connection"""
        self.stop_file_watching()
        if self.ws:
            self.ws.close()
            
    def get_module_functions(self, module, parent_path=""):
        response = self.send_request(f"{module}.pixcGetDescription", [False])
        response_data = json.loads(response['result'][0])
        functions = []
        
        for api_item in response_data['api']:
            if api_item['name'] not in self.ignored_functions:
                if api_item['kind'] == "ns":  # It's a namespace/folder
                    
                    # Build the full path for this namespace
                    current_path = f"{parent_path}.{api_item['name']}" if parent_path else api_item['name']
                    
                    # Recursively get functions from this namespace
                    if 'elems' in api_item:
                        # Handle nested elements directly
                        for elem in api_item['elems']:
                            if elem['kind'] == 'fn':
                                # Include the module name in the path
                                full_function_path = f"{module}.{current_path}.{elem['name']}"
                                functions.append(full_function_path)
                    else:
                        # Recursively call for nested namespaces
                        nested_functions = self.get_module_functions(f"{module}.{api_item['name']}", current_path)
                        functions.extend(nested_functions)
                        
                elif api_item['kind'] == "fn":  # It's a function
                    # For root-level functions, include the module name
                    if parent_path:
                        full_function_path = f"{parent_path}.{api_item['name']}"
                    else:
                        full_function_path = f"{module}.{api_item['name']}"
                    functions.append(full_function_path)
        
        return functions

    def get_funcBodyState(self, function):
        response = self.send_request("Pixera.WebViews.getFuncBodyState",[function])
        response_data = json.loads(response['result'][0])['body']
        return response_data

    def save_function(self, function_name, function_body, file_prefix):        
        # Split function name by dots to get module and function
        parts = function_name.split('.')
        if len(parts) >= 2:
            module_name = parts[0]
            
            # Create the full directory path for nested structures
            if len(parts) >= 3:
                # Handle nested folders: "Module.Folder.SubFolder.Function"
                nested_path = '/'.join(parts[1:-1])  # All parts except first (module) and last (function)
                function_name_only = parts[-1]  # Just the function name
                
                # Create full directory path
                full_dir = f"{file_prefix}/{module_name}/{nested_path}"
                if not os.path.exists(full_dir):
                    os.makedirs(full_dir)
                
                file_path = f"{full_dir}/{function_name_only}.lua"
            else:
                # Simple case: "Module.Function"
                function_name_only = parts[1]
                module_dir = f"{file_prefix}/{module_name}"
                if not os.path.exists(module_dir):
                    os.makedirs(module_dir)
                
                file_path = f"{module_dir}/{function_name_only}.lua"
        else:
            # Fallback for functions without module prefix            
            file_path = f"{file_prefix}/{function_name}.lua"
        
        with open(file_path, "w", newline='') as f:
            f.write(function_body)
        
        return file_path
            
    def upload_function(self, function_name, lua_file):
        """
        Upload a function from local file to Pixera.
        
        Args:
            function_name: Full path of the function (e.g., "Module.Function")
            lua_file: Path to the local .lua file
            
        Returns:
            dict: Response from Pixera
        """
        try:
            with open(lua_file, "r") as f:
                function_body = f.read()
            
            # Handle empty function bodies - ensure at least a newline
            if not function_body.strip():
                function_body = "\n"  # Ensure there's at least a newline for empty functions
            
            # Create the function state object
            func_state = {
                "isDirty": False,
                "body": function_body
            }
            
            # Upload to Pixera
            response = self.send_request(
                "Pixera.WebViews.setFuncBodyState", 
                [function_name, json.dumps(func_state)]
            )
            
            # Notify Pixera that the function has been updated
            self.send_webNotification("funcBodyStateSet", function_name)
            
            return response
            
        except FileNotFoundError:
            print(f"❌ File not found: {lua_file}")
            return None
        except Exception as e:
            print(f"❌ Error uploading {function_name}: {e}")
            return None
    
    def download_modules(self) -> list[dict]:
        if os.path.exists(self.module_folder):
            if self.auto_delete:
                print("-" * 10)
                print(f"Deleting {self.module_folder} folder")
                print("-" * 10)
                shutil.rmtree(self.module_folder)
                os.makedirs(self.module_folder)
                return self._download_from_pixera()
            else:
                print("-" * 10)
                print(f"Found {self.module_folder} folder, overwrite local files? (y/n)")
                user_input = input().lower()
                if user_input == "y":
                    print("-" * 10)
                    shutil.rmtree(self.module_folder)
                    os.makedirs(self.module_folder)
                    return self._download_from_pixera()
                elif user_input == "n":
                    print("Upload local files to Pixera? (y/n)")
                    if input().lower() == "y":
                        print("Uploading local files to Pixera...")
                        self._upload_to_pixera()
                        return self._download_from_pixera()
                    else:
                        print("Exiting...")
                        exit()
        else:
            os.makedirs(self.module_folder)
            return self._download_from_pixera()
    
    def _download_from_pixera(self) -> list[dict]:
        """Download all modules and functions from Pixera"""
        response = self.send_request("pixcGetRootAddressDescriptions", [])
        response_data = json.loads(response['result'][0])
        modules = []
        for address in response_data['addresses']:
            if address['address'] not in self.ignored_modules:
                module = {
                    "name": address['address'],
                    "functions": self.get_module_functions(address['address'])
                }
                modules.append(module)
                
        for module in modules:
            module_name = module['name']
            functions = module['functions']
            
            print(f"Syncing module: {module_name} ({len(functions)} functions)")
            
            for function_path in functions:
                try:
                    response = self.get_funcBodyState(function_path)
                    self.save_function(function_path, response, self.module_folder)
                    print(f"Saved: {function_path}")
                except Exception as e:
                    print(f"Failed to save {function_path}: {e}")
        
        return modules
    
    def _upload_to_pixera(self) -> list[dict]:
        """Upload all local files to Pixera"""
        print("Scanning local files...")
        uploaded_modules = []
        
        # Walk through the modules folder
        for root, dirs, files in os.walk(self.module_folder):
            for file in files:
                if file.endswith('.lua'):
                    # Get the relative path from modules folder
                    rel_path = os.path.relpath(os.path.join(root, file), self.module_folder)
                    # Convert path separators to dots for function name
                    function_name = rel_path.replace('.lua', '').replace(os.sep, '.')
                    
                    file_path = os.path.join(root, file)
                    try:
                        self.upload_function(function_name, file_path)
                        print(f"Uploaded: {function_name}")
                    except Exception as e:
                        print(f"Failed to upload {function_name}: {e}")
        
        return uploaded_modules