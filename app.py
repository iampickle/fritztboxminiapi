#!/usr/bin/env python3
"""
Fritz!Box Smart Home Mini API
Provides REST endpoints to list devices and toggle switch states
"""

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
import requests
from xml.etree import ElementTree as ET
import hashlib
from typing import List, Dict, Any, Optional
from pydantic import BaseModel
import uvicorn
from datetime import datetime
import os
import yaml
from pathlib import Path

def load_config():
    """Load configuration from config.yaml or environment variables"""
    config = {
        "fritz_url": os.getenv("FRITZ_URL", "http://192.168.188.1"),
        "fritz_user": os.getenv("FRITZ_USER", ""),
        "fritz_password": os.getenv("FRITZ_PASSWORD", "")
    }
    
    # Try to load from fritz.yaml, config.yaml or config.yml if mounted
    config_paths = [
        Path("/config/fritz.yaml"),
        Path("/config/fritz.yml"), 
        Path("/config/config.yaml"), 
        Path("/config/config.yml")
    ]
    config_loaded = False
    
    for config_path in config_paths:
        if config_path.exists():
            try:
                with open(config_path, 'r') as f:
                    yaml_config = yaml.safe_load(f)
                    
                print(f"✅ Loaded config from {config_path}")
                config_loaded = True
                
                # Extract Fritz!Box config from the yaml structure
                if 'fritz' in yaml_config:
                    fritz_config = yaml_config['fritz']
                    config["fritz_url"] = fritz_config.get("url", config["fritz_url"])
                    config["fritz_user"] = fritz_config.get("user", config["fritz_user"])
                    config["fritz_password"] = fritz_config.get("password", config["fritz_password"])
                    print(f"📡 Fritz URL: {config['fritz_url']}")
                    print(f"👤 Fritz User: {config['fritz_user']}")
                    break
                elif 'fritzbox' in yaml_config:
                    fritz_config = yaml_config['fritzbox']
                    config["fritz_url"] = fritz_config.get("url", config["fritz_url"])
                    config["fritz_user"] = fritz_config.get("user", config["fritz_user"])
                    config["fritz_password"] = fritz_config.get("password", config["fritz_password"])
                    print(f"📡 Fritz URL: {config['fritz_url']}")
                    print(f"👤 Fritz User: {config['fritz_user']}")
                    break
                        
            except Exception as e:
                print(f"⚠️  Warning: Could not load {config_path}: {e}")
                continue
    
    if not config_loaded:
        print("ℹ️  No config file found, using environment variables or defaults")
    
    # Validate required config
    if not config["fritz_user"] or not config["fritz_password"]:
        print("❌ Error: Fritz!Box user and password must be configured!")
        print("   Either set environment variables FRITZ_USER and FRITZ_PASSWORD")
        print("   or add to config.yaml:")
        print("   fritz:")
        print("     url: http://192.168.1.1")
        print("     user: your_user")
        print("     password: your_password")
        exit(1)
    
    return config

# Load configuration
CONFIG = load_config()
FRITZ_URL = CONFIG["fritz_url"]
FRITZ_USER = CONFIG["fritz_user"] 
FRITZ_PASSWORD = CONFIG["fritz_password"]

# FastAPI app
app = FastAPI(
    title="Fritz!Box Smart Home API",
    description="Mini API to control Fritz!Box Smart Home devices",
    version="1.0.0"
)

# Global session ID storage (in production, use proper session management)
current_sid = None
sid_expires = None

class Device(BaseModel):
    ain: str
    name: str
    manufacturer: str
    product: str
    functions: List[str]
    switch_state: Optional[str] = None
    power_consumption_w: Optional[float] = None
    temperature_celsius: Optional[float] = None
    heating_target_temp: Optional[float] = None

class DeviceToggleRequest(BaseModel):
    ain: str
    state: Optional[str] = None  # "on", "off", or None for toggle

class FritzBoxAPI:
    def __init__(self, url: str, username: str, password: str):
        self.url = url
        self.username = username
        self.password = password
        self.sid = None
        self.sid_timestamp = None
        self.session_timeout = 3600  # 1 hour session timeout
    
    def is_session_valid(self) -> bool:
        """Check if current session is still valid"""
        if not self.sid or self.sid == "0000000000000000":
            return False
            
        # Check if session has timed out
        if self.sid_timestamp:
            import time
            current_time = time.time()
            if current_time - self.sid_timestamp > self.session_timeout:
                print("🔄 Session timed out, will re-login")
                return False
        
        # Test session with a simple API call
        try:
            test_response = requests.get(
                f"{self.url}/login_sid.lua",
                params={"sid": self.sid},
                timeout=5
            )
            
            if test_response.status_code == 200:
                # Check if SID is still valid in response
                if self.sid in test_response.text and "0000000000000000" not in test_response.text:
                    return True
            
            print("🔄 Session validation failed, will re-login")
            return False
            
        except Exception as e:
            print(f"🔄 Session validation error: {e}, will re-login")
            return False
    
    def ensure_valid_session(self) -> str:
        """Ensure we have a valid session, login if necessary"""
        if not self.is_session_valid():
            print("🔐 Session invalid, performing fresh login...")
            return self.login()
        return self.sid
    
    def login(self) -> str:
        """Login to Fritz!Box and return session ID"""
        try:
            # 1. Get challenge
            challenge_req = requests.get(f"{self.url}/login_sid.lua", timeout=10)
            challenge_xml = ET.fromstring(challenge_req.text)
            challenge = challenge_xml.find("Challenge").text
            
            # 2. Calculate response
            challenge_response = challenge + "-" + hashlib.md5(
                (challenge + "-" + self.password).encode('utf-16le')
            ).hexdigest()
            
            # 3. Login with response
            login_req = requests.get(f"{self.url}/login_sid.lua", params={
                "username": self.username,
                "response": challenge_response
            }, timeout=10)
            
            login_xml = ET.fromstring(login_req.text)
            sid = login_xml.find("SID").text
            
            if sid == "0000000000000000":
                raise Exception("Login failed - invalid credentials")
            
            self.sid = sid
            # Set timestamp for session validation
            import time
            self.sid_timestamp = time.time()
            print(f"✅ Successfully logged in with SID: {sid}")
            return sid
            
        except Exception as e:
            raise HTTPException(status_code=401, detail=f"Fritz!Box login failed: {str(e)}")
    
    def get_devices(self) -> list:
        """Get all Smart Home devices"""
        self.ensure_valid_session()
        
        try:
            response = requests.get(f"{self.url}/webservices/homeautoswitch.lua", params={
                "switchcmd": "getswitchlist",
                "sid": self.sid
            }, timeout=10)
            
            response.raise_for_status()
            device_ains = response.text.strip().split(",")
            devices = []
            
            for ain in device_ains:
                if ain:  # Skip empty strings
                    ain_clean = ain.strip()
                    
                    # Get device name
                    name_response = requests.get(f"{self.url}/webservices/homeautoswitch.lua", params={
                        "switchcmd": "getswitchname",
                        "ain": ain_clean,
                        "sid": self.sid
                    }, timeout=10)
                    
                    # Get device state
                    state_response = requests.get(f"{self.url}/webservices/homeautoswitch.lua", params={
                        "switchcmd": "getswitchstate",
                        "ain": ain_clean,
                        "sid": self.sid
                    }, timeout=10)
                    
                    devices.append({
                        "ain": ain_clean,
                        "name": name_response.text.strip(),
                        "state": state_response.text.strip() == "1"
                    })
            
            return devices
            
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to get devices: {str(e)}")
    
    def toggle_device(self, ain: str, target_state: Optional[str] = None) -> Dict[str, Any]:
        """Toggle device state or set to specific state"""
        self.ensure_valid_session()
        
        try:
            # Get current state
            current_state_response = requests.get(
                f"{self.url}/webservices/homeautoswitch.lua",
                params={"ain": ain, "switchcmd": "getswitchstate", "sid": self.sid},
                timeout=10
            )
            
            current_state = current_state_response.text.strip()
            current_state_text = "ON" if current_state == "1" else "OFF"
            
            # Determine target action
            if target_state:
                target_state = target_state.upper()
                if target_state == "ON":
                    switch_cmd = "setswitchon"
                    action = "ON"
                elif target_state == "OFF":
                    switch_cmd = "setswitchoff"
                    action = "OFF"
                else:
                    raise HTTPException(status_code=400, detail="Invalid state. Use 'on' or 'off'")
            else:
                # Toggle current state
                if current_state == "1":
                    switch_cmd = "setswitchoff"
                    action = "OFF"
                else:
                    switch_cmd = "setswitchon"
                    action = "ON"
            
            # Execute switch command
            switch_response = requests.get(
                f"{self.url}/webservices/homeautoswitch.lua",
                params={"ain": ain, "switchcmd": switch_cmd, "sid": self.sid},
                timeout=10
            )
            
            # Verify new state
            import time
            time.sleep(0.5)  # Small delay for state change
            
            new_state_response = requests.get(
                f"{self.url}/webservices/homeautoswitch.lua",
                params={"ain": ain, "switchcmd": "getswitchstate", "sid": self.sid},
                timeout=10
            )
            new_state = "ON" if new_state_response.text.strip() == "1" else "OFF"
            
            # Get power consumption if available
            power_w = None
            try:
                power_response = requests.get(
                    f"{self.url}/webservices/homeautoswitch.lua",
                    params={"ain": ain, "switchcmd": "getswitchpower", "sid": self.sid},
                    timeout=10
                )
                if power_response.text.strip():
                    try:
                        power_mw = int(power_response.text.strip())
                        power_w = power_mw / 1000
                    except (ValueError, TypeError):
                        power_w = None
            except:
                pass
            
            return {
                "ain": ain,
                "previous_state": current_state_text,
                "new_state": new_state,
                "action_performed": action,
                "power_consumption_w": power_w,
                "timestamp": datetime.now().isoformat()
            }
            
        except Exception as e:
            if "timeout" in str(e).lower():
                raise HTTPException(status_code=504, detail="Fritz!Box timeout")
            raise HTTPException(status_code=500, detail=f"Failed to toggle device: {str(e)}")

# Initialize Fritz!Box API
fritz_api = FritzBoxAPI(FRITZ_URL, FRITZ_USER, FRITZ_PASSWORD)

def normalize_ain(ain: str) -> str:
    """Normalize AIN by adding space after 5 digits if missing"""
    # Remove any existing spaces
    ain_clean = ain.replace(" ", "")
    
    # Add space after 5 digits if the AIN is longer than 5 characters
    if len(ain_clean) > 5:
        return f"{ain_clean[:5]} {ain_clean[5:]}"
    return ain_clean

def find_device_by_ain(devices: List[Device], search_ain: str) -> Optional[Device]:
    """Find device by AIN, supporting both formats (with and without spaces)"""
    # First try exact match
    for device in devices:
        if device.ain == search_ain:
            return device
    
    # Try normalized match
    normalized_search = normalize_ain(search_ain)
    for device in devices:
        if device.ain == normalized_search:
            return device
        
    # Try with spaces removed from device AIN
    for device in devices:
        if device.ain.replace(" ", "") == search_ain.replace(" ", ""):
            return device
    
    return None

@app.get("/")
async def root():
    """API root endpoint"""
    return {
        "message": "Fritz!Box Smart Home Mini API",
        "version": "1.0.0",
        "endpoints": {
            "devices": "/devices",
            "toggle": "/devices/{ain}/toggle",
            "switch": "/devices/{ain}/switch"
        }
    }

@app.get("/devices", response_model=List[Device])
async def list_devices():
    """Get list of all Fritz!Box Smart Home devices"""
    devices = fritz_api.get_devices()
    return devices

@app.get("/devices/switches")
async def list_switch_devices():
    """Get list of devices that support switching"""
    devices = fritz_api.get_devices()
    switch_devices = [device for device in devices if "Switch" in device.functions]
    return switch_devices

@app.post("/devices/{ain}/toggle")
@app.get("/devices/{ain}/toggle")
async def toggle_device(ain: str):
    """Toggle device state (ON -> OFF, OFF -> ON)"""
    devices = fritz_api.get_devices()
    device = find_device_by_ain(devices, ain)
    
    if not device:
        raise HTTPException(status_code=404, detail=f"Device with AIN '{ain}' not found")
    
    if "Switch" not in device.functions:
        raise HTTPException(status_code=400, detail=f"Device '{device.name}' does not support switching")
    
    result = fritz_api.toggle_device(device.ain)
    return result

@app.post("/devices/{ain}/switch")
@app.get("/devices/{ain}/switch")
async def switch_device(ain: str, state: str = Query(..., description="Target state: 'on' or 'off'")):
    """Set device to specific state"""
    devices = fritz_api.get_devices()
    device = find_device_by_ain(devices, ain)
    
    if not device:
        raise HTTPException(status_code=404, detail=f"Device with AIN '{ain}' not found")
    
    if "Switch" not in device.functions:
        raise HTTPException(status_code=400, detail=f"Device '{device.name}' does not support switching")
    
    result = fritz_api.toggle_device(device.ain, target_state=state)
    return result

@app.get("/devices/{ain}")
async def get_device(ain: str):
    """Get specific device by AIN"""
    devices = fritz_api.get_devices()
    device = find_device_by_ain(devices, ain)
    
    if not device:
        raise HTTPException(status_code=404, detail=f"Device with AIN '{ain}' not found")
    return device

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    try:
        # Try to login to verify connection
        fritz_api.login()
        return {
            "status": "healthy",
            "fritz_connection": "ok",
            "timestamp": datetime.now().isoformat()
        }
    except Exception as e:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "fritz_connection": "failed",
                "error": str(e),
                "timestamp": datetime.now().isoformat()
            }
        )

if __name__ == "__main__":
    print("🏠 Starting Fritz!Box Smart Home Mini API...")
    print(f"📡 Fritz!Box URL: {FRITZ_URL}")
    print(f"👤 User: {FRITZ_USER}")
    print("🚀 Starting server on http://localhost:8000")
    print("📚 API docs available at http://localhost:8000/docs")
    
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False)
