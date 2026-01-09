"""
Solar Curtailment Control System
==================================

A closed-loop control system that dynamically limits solar production during negative
feed-in pricing periods while maintaining home load and battery charging.

Overview
--------
This system monitors energy prices and automatically curtails solar production when
feed-in prices are negative (you pay to export), preventing financial losses while
ensuring your home load and battery charging needs are met.
The problem with a lot of existing installations is that they are not battery-aware, 
which means when the _system_ curtailment is active, the battery cannot charge at all (starved of power).

How It Works
------------
1. **State Management**: The system operates in two states:
   - UNLIMITED: Normal operation, no curtailment applied
   - LIMITED: Active curtailment to prevent grid export

2. **Price-Based Control**: 
   - Enables limiting when feed-in price < $0.00/kWh (you pay to export)
   - Disables limiting when feed-in price > $0.01/kWh (hysteresis prevents oscillation)
   
3. **Dynamic Limit Calculation**:
   The system calculates an optimal production limit using feedforward control:
   
   limit = load + base_headroom + battery_headroom - grid_export_error
   
   Where:
   - load: Current home power consumption (W)
   - base_headroom: Safety margin to prevent import (default 100W)
   - battery_headroom: Additional power for battery charging (0-5000W, SOC dependent)
   - grid_export_error: Current grid export that needs correction (only if positive)

4. **Battery-Aware Charging**:
   Battery headroom varies with State of Charge (SOC):
   - SOC ≥ 98%: 0W headroom (battery full, limit to load only)
   - SOC ≤ 95%: 5000W headroom (allow full battery charging)
   - 95% < SOC < 98%: Linear interpolation between 5000W and 0W
   
   Formula: headroom = 5000 * (98 - SOC) / (98 - 95)

5. **Rate Limiting**:
   To prevent rapid oscillations and stress on the inverter, limit changes are
   constrained to ±1000W per control cycle (5 seconds = max 200W/s rate of change).

Math Details
------------
The feedforward controller uses a simple but effective approach:

Target = Load + Headroom

If we're exporting to grid (grid_power > 0), we've overshot and need to reduce:
Target = Target - grid_power

This creates a self-correcting system that converges to zero grid export while
maintaining load + battery charging requirements.

The battery headroom function provides smooth transitions (assuming 5000 is the max charging power):
- At 98% SOC: headroom = 5000 * (98-98)/3 = 0W
- At 96.5% SOC: headroom = 5000 * (98-96.5)/3 = 2500W  
- At 95% SOC: headroom = 5000 * (98-95)/3 = 5000W

Configuration Requirements
--------------------------
Before running, you must set these three variables below:
1. HOME_ASSISTANT_URL: Your Home Assistant instance URL
2. HOME_ASSISTANT_TOKEN: Long-lived access token from HA
3. ENPHASE_TOKEN: JWT token from your Enphase IQ Gateway

To get your Home Assistant token:
- Go to your profile in Home Assistant
- Scroll to "Long-Lived Access Tokens"
- Click "Create Token"

To get your Enphase token:
- Visit: https://entrez.enphase.com
- Generate a token for your gateway
"""

# =============================================================================
# CONFIGURATION VARIABLES - UPDATE THESE!
# =============================================================================

# Home Assistant Configuration
HOME_ASSISTANT_URL = "http://homeassistant.local:8123"
HOME_ASSISTANT_TOKEN = "<<TOKEN HERE>>"

# Home Assistant Entity IDs
SOLAR_POWER_ENTITY = "sensor.elcunto_solar_power_2"
LOAD_POWER_ENTITY = "sensor.elcunto_load_power_2"
GRID_POWER_ENTITY = "sensor.elcunto_grid_power"
BATTERY_SOC_ENTITY = "sensor.elcunto_battery"
BATTERY_POWER_ENTITY = "sensor.elcunto_battery_power_2"
FEED_IN_PRICE_ENTITY = "sensor.belair_feed_in_price"

# Enphase IQ Gateway Configuration - generate on from https://entrez.enphase.com
ENPHASE_URL = "https://172.30.1.1"
ENPHASE_TOKEN = "<<enphase token here>>"

# =============================================================================

import time
import requests
import urllib3
from dataclasses import dataclass
from enum import Enum
from typing import Optional

# Disable SSL warnings for self-signed cert on Enphase
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# =============================================================================
# Configuration
# =============================================================================

@dataclass
class HomeAssistantConfig:
    url: str = HOME_ASSISTANT_URL
    token: str = HOME_ASSISTANT_TOKEN

    # Entity IDs
    solar_power: str = SOLAR_POWER_ENTITY
    load_power: str = LOAD_POWER_ENTITY
    grid_power: str = GRID_POWER_ENTITY
    battery_soc: str = BATTERY_SOC_ENTITY
    battery_power: str = BATTERY_POWER_ENTITY
    feed_in_price: str = FEED_IN_PRICE_ENTITY


@dataclass
class EnphaseConfig:
    url: str = ENPHASE_URL
    token: str = ENPHASE_TOKEN
    slew_rate: float = 50.0


@dataclass
class ControllerConfig:
    # Price thresholds with hysteresis
    price_limit_threshold: float = 0.0
    price_unlimit_threshold: float = 0.01

    # Battery thresholds
    battery_soc_high: float = 98.0
    battery_soc_low: float = 95.0

    # Power headroom
    battery_charging_headroom: float = 5000.0
    base_headroom: float = 100.0

    # Control loop
    update_interval: float = 5.0
    max_limit_change_rate: float = 1000.0
    min_limit: float = 0.0


class ControlState(Enum):
    LIMITED = "limited"
    UNLIMITED = "unlimited"


@dataclass
class SystemState:
    current_solar_power: float
    load_power: float
    net_grid: float
    battery_soc: float
    battery_power: float
    feed_in_price: float


# =============================================================================
# Home Assistant Client
# =============================================================================

class HomeAssistantClient:
    """Client for reading sensor data from Home Assistant."""

    def __init__(self, config: HomeAssistantConfig):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {config.token}",
            "Content-Type": "application/json",
        })

    def get_state(self, entity_id: str) -> float:
        """Get the current state of an entity as a float."""
        url = f"{self.config.url}/api/states/{entity_id}"
        response = self.session.get(url, timeout=10)
        response.raise_for_status()

        data = response.json()
        state = data.get("state")

        if state in ("unavailable", "unknown", None):
            raise ValueError(f"Entity {entity_id} is {state}")

        return float(state)

    def get_system_state(self) -> SystemState:
        """Fetch all sensor values and return SystemState."""
        return SystemState(
            current_solar_power=self.get_state(self.config.solar_power),
            load_power=self.get_state(self.config.load_power),
            net_grid=self.get_state(self.config.grid_power),
            battery_soc=self.get_state(self.config.battery_soc),
            battery_power=self.get_state(self.config.battery_power),
            feed_in_price=self.get_state(self.config.feed_in_price),
        )


# =============================================================================
# Enphase IQ Gateway Client
# =============================================================================

class EnphaseClient:
    """Client for controlling Enphase IQ Gateway production limits."""

    def __init__(self, config: EnphaseConfig):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {config.token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        self.session.verify = False  # Self-signed cert

    def set_limit(self, limit_watts: float) -> dict:
        """Set the production export limit in watts."""
        url = f"{self.config.url}/ivp/ss/dpel"
        payload = {
            "dynamic_pel_settings": {
                "enable": True,
                "export_limit": False,
                "limit_value_W": float(limit_watts),
                "slew_rate": self.config.slew_rate,
                "enable_dynamic_limiting": False,
            },
            "filename": "site_settings",
            "version": "00.00.01",
        }

        response = self.session.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return response.json() if response.text else {}

    def turn_off_limit(self) -> dict:
        """Disable the production limit."""
        url = f"{self.config.url}/ivp/ss/dpel"
        payload = {
            "dynamic_pel_settings": {
                "enable": False,
            }
        }

        response = self.session.post(url, json=payload, timeout=10)
        response.raise_for_status()
        return response.json() if response.text else {}


# =============================================================================
# Controller
# =============================================================================

class SolarCurtailmentController:
    """Closed-loop controller for solar curtailment during negative feed-in prices."""

    def __init__(self, config: ControllerConfig, enphase: EnphaseClient):
        self.config = config
        self.enphase = enphase

        self.state = ControlState.UNLIMITED
        self.current_limit: Optional[float] = None

    def update(self, system: SystemState) -> dict:
        """Main control loop update."""
        result = {
            "state": self.state.value,
            "action": "none",
            "limit": self.current_limit,
            "reason": "",
        }

        should_limit = self._should_limit(system.feed_in_price)

        # State transitions
        if should_limit and self.state == ControlState.UNLIMITED:
            self.state = ControlState.LIMITED
            result["action"] = "enable_limiting"
            result["reason"] = f"Feed-in price (${system.feed_in_price:.3f}) below threshold"

        elif not should_limit and self.state == ControlState.LIMITED:
            self.state = ControlState.UNLIMITED
            self.enphase.turn_off_limit()
            self.current_limit = None
            result["action"] = "disable_limiting"
            result["reason"] = f"Feed-in price (${system.feed_in_price:.3f}) above threshold"
            result["state"] = self.state.value
            result["limit"] = None
            return result

        # Apply limit if in limited state
        if self.state == ControlState.LIMITED:
            new_limit = self._calculate_limit(system)
            new_limit = self._apply_rate_limit(new_limit)

            self.enphase.set_limit(new_limit)
            self.current_limit = new_limit

            result["action"] = "set_limit"
            result["limit"] = new_limit
            result["reason"] = self._get_limit_reason(system)

        result["state"] = self.state.value
        return result

    def _should_limit(self, feed_in_price: float) -> bool:
        """Determine if limiting should be active, with hysteresis."""
        if self.state == ControlState.UNLIMITED:
            return feed_in_price < self.config.price_limit_threshold
        else:
            return feed_in_price < self.config.price_unlimit_threshold

    def _calculate_limit(self, system: SystemState) -> float:
        """Calculate the appropriate solar limit - simple feedforward approach."""
        base_limit = system.load_power + self.config.base_headroom
        battery_headroom = self._get_battery_headroom(system.battery_soc)

        target_limit = base_limit + battery_headroom

        # Only correct if we're EXPORTING (positive grid = bad)
        # Leave it alone if we're importing (already achieving goal)
        if system.net_grid > 0:
            # We're exporting - reduce limit to compensate
            target_limit -= system.net_grid

        return max(target_limit, self.config.min_limit)

    def _get_battery_headroom(self, battery_soc: float) -> float:
        """Calculate battery charging headroom based on SOC."""
        if battery_soc >= self.config.battery_soc_high:
            return 0.0
        elif battery_soc <= self.config.battery_soc_low:
            return self.config.battery_charging_headroom
        else:
            range_size = self.config.battery_soc_high - self.config.battery_soc_low
            position = (self.config.battery_soc_high - battery_soc) / range_size
            return self.config.battery_charging_headroom * position

    def _apply_rate_limit(self, new_limit: float) -> float:
        """Apply rate limiting to prevent sudden changes."""
        if self.current_limit is None:
            return new_limit

        max_change = self.config.max_limit_change_rate
        change = new_limit - self.current_limit

        if abs(change) > max_change:
            return self.current_limit + (max_change if change > 0 else -max_change)
        return new_limit

    def _get_limit_reason(self, system: SystemState) -> str:
        """Generate a human-readable reason for the current limit."""
        if system.battery_soc >= self.config.battery_soc_high:
            return f"Battery full ({system.battery_soc:.1f}%), limiting to load"
        else:
            return f"Battery {system.battery_soc:.1f}%, charging headroom active"

    def shutdown(self):
        """Clean shutdown - remove any active limits."""
        if self.state == ControlState.LIMITED:
            print("Removing limit on shutdown...")
            self.enphase.turn_off_limit()


# =============================================================================
# Main
# =============================================================================

def main():
    # Initialize configurations using externalized variables
    ha_config = HomeAssistantConfig()
    enphase_config = EnphaseConfig()
    controller_config = ControllerConfig()

    # Initialize clients
    ha_client = HomeAssistantClient(ha_config)
    enphase_client = EnphaseClient(enphase_config)
    controller = SolarCurtailmentController(controller_config, enphase_client)

    print("=" * 60)
    print("Solar Curtailment Controller")
    print("=" * 60)
    print(f"Home Assistant: {ha_config.url}")
    print(f"Enphase Gateway: {enphase_config.url}")
    print(f"Limit when price < ${controller_config.price_limit_threshold:.2f}/kWh")
    print(f"Unlimit when price > ${controller_config.price_unlimit_threshold:.2f}/kWh")
    print("=" * 60)

    try:
        while True:
            try:
                # Fetch current state from Home Assistant
                system = ha_client.get_system_state()

                # Run control loop
                result = controller.update(system)

                # Log status
                print(f"\n[{time.strftime('%H:%M:%S')}] "
                      f"Solar: {system.current_solar_power:,.0f}W | "
                      f"Load: {system.load_power:,.0f}W | "
                      f"Grid: {system.net_grid:+,.0f}W | "
                      f"Batt: {system.battery_soc:.0f}% | "
                      f"Price: ${system.feed_in_price:.3f}")

                limit_str = f"{result['limit']:,.0f}W" if result['limit'] else "OFF"
                print(f"  State: {result['state']} | Limit: {limit_str} | Action: {result['action']}")

                if result['reason']:
                    print(f"  Reason: {result['reason']}")

            except requests.RequestException as e:
                print(f"\n[{time.strftime('%H:%M:%S')}] ERROR: {e}")
            except ValueError as e:
                print(f"\n[{time.strftime('%H:%M:%S')}] SENSOR ERROR: {e}")

            time.sleep(controller_config.update_interval)

    except KeyboardInterrupt:
        print("\n\nShutting down...")
        controller.shutdown()
        print("Done.")


if __name__ == "__main__":
    main()
