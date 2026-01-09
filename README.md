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
