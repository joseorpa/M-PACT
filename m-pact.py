import tarfile
import json
import re
import pandas as pd
from io import StringIO
from tabulate import tabulate
from typing import Dict, List, Any, Callable, Optional, Tuple, Set
from abc import ABC, abstractmethod
import logging
from pathlib import Path
import os
import argparse
import zipfile
from enum import Enum
import time
import yaml


# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class ArchiveType(Enum):
    """Enum to represent different archive types."""
    MUST_GATHER = "must_gather"
    UNKNOWN = "unknown"


def detect_archive_type(file_path: str) -> Tuple[ArchiveType, str]:
    """
    Detect whether the input file is a must-gather archive.
    
    Args:
        file_path: Path to the archive file
        
    Returns:
        Tuple of (ArchiveType, descriptive_message)
    """
    path = Path(file_path)
    
    if not path.exists():
        return ArchiveType.UNKNOWN, f"File not found: {file_path}"
    
    if not path.is_file():
        return ArchiveType.UNKNOWN, f"Path is not a file: {file_path}"
    
    try:
        # Check if it's a tar.gz file
        if path.suffix.lower() in ['.gz', '.tgz'] or path.name.endswith('.tar.gz'):
            with tarfile.open(file_path, "r:gz") as tar:
                # Get list of all files in the archive
                file_list = [member.name for member in tar.getmembers() if member.isfile()]
                # Check for must-gather specific patterns
                # Must-gather archives have a distinctive directory structure:
                # 1. Top-level: must-gather.local.XXXXX/
                # 2. Second-level: quay-io-openshift-release-dev-ocp-v4-0-art-dev-sha256-XXXXX/
                # 3. Unique directories like etcd_info/, host_service_logs/, network_logs/, static-pods/
                must_gather_indicators = [
                    "must-gather.local.",
                    "quay-io-openshift-release-dev-ocp-v4-0-art-dev-sha256-",
                    "etcd_info/",
                    "host_service_logs/",
                    "network_logs/",
                    "static-pods/"
                ]
                
                must_gather_score = 0
                
                # Count must-gather indicators
                for indicator in must_gather_indicators:
                    if any(indicator in f for f in file_list):
                        must_gather_score += 1
                
                # Decision logic
                if must_gather_score > 0:
                    return ArchiveType.MUST_GATHER, f"Detected must-gather archive (found {must_gather_score} must-gather indicators)"
                else:
                    return ArchiveType.UNKNOWN, "Could not determine archive type from contents"
        
        # Check if it's a zip file
        elif path.suffix.lower() == '.zip':
            with zipfile.ZipFile(file_path, 'r') as zip_file:
                file_list = zip_file.namelist()
                
                # Similar logic for zip files
                # Must-gather archives have a distinctive directory structure
                must_gather_indicators = [
                    "must-gather.local.",
                    "quay-io-openshift-release-dev-ocp-v4-0-art-dev-sha256-",
                    "etcd_info/",
                    "host_service_logs/",
                    "network_logs/",
                    "static-pods/"
                ]
                
                must_gather_score = sum(1 for indicator in must_gather_indicators 
                                      if any(indicator in f for f in file_list))
                
                if must_gather_score > 0:
                    return ArchiveType.MUST_GATHER, f"Detected must-gather zip archive (found {must_gather_score} must-gather indicators)"
                else:
                    return ArchiveType.UNKNOWN, "Zip file doesn't match known patterns"
        
        else:
            return ArchiveType.UNKNOWN, f"Unsupported file type: {path.suffix}"
            
    except Exception as e:
        return ArchiveType.UNKNOWN, f"Error reading archive: {str(e)}"


def merge_hostsubnet_to_nodes(base_path: str = "sample/config") -> None:
    """
    Merge hostsubnet networking information into corresponding node files.
    
    Args:
        base_path: Base path to the config directory containing node and hostsubnet folders
    """
    node_path = os.path.join(base_path, "node")
    hostsubnet_path = os.path.join(base_path, "hostsubnet")
    
    if not os.path.exists(node_path) or not os.path.exists(hostsubnet_path):
        logger.error(f"Required directories not found: {node_path} or {hostsubnet_path}")
        return
    
    # Read all hostsubnet files
    hostsubnets = {}
    for filename in os.listdir(hostsubnet_path):
        if filename.endswith('.json'):
            filepath = os.path.join(hostsubnet_path, filename)
            try:
                with open(filepath, 'r') as f:
                    hostsubnet_data = json.load(f)
                    node_name = hostsubnet_data.get('metadata', {}).get('name')
                    if node_name:
                        hostsubnets[node_name] = hostsubnet_data
                        logger.info(f"Loaded hostsubnet data for {node_name}")
            except Exception as e:
                logger.error(f"Error reading hostsubnet file {filename}: {e}")
    
    # Update node files with hostsubnet information
    updated_count = 0
    for filename in os.listdir(node_path):
        if filename.endswith('.json') and not filename.startswith('logs'):
            filepath = os.path.join(node_path, filename)
            try:
                with open(filepath, 'r') as f:
                    node_data = json.load(f)
                
                node_name = node_data.get('metadata', {}).get('name')
                if node_name and node_name in hostsubnets:
                    # Add hostsubnet information to the node
                    hostsubnet_info = hostsubnets[node_name]
                    
                    # Create networking section if it doesn't exist
                    if 'networking' not in node_data:
                        node_data['networking'] = {}
                    
                    # Add hostsubnet data
                    node_data['networking']['hostSubnet'] = {
                        'hostIP': hostsubnet_info.get('hostIP'),
                        'subnet': hostsubnet_info.get('subnet'),
                        'uid': hostsubnet_info.get('metadata', {}).get('uid'),
                        'resourceVersion': hostsubnet_info.get('metadata', {}).get('resourceVersion'),
                        'creationTimestamp': hostsubnet_info.get('metadata', {}).get('creationTimestamp')
                    }
                    
                    # Write back the updated node file
                    with open(filepath, 'w') as f:
                        json.dump(node_data, f, separators=(',', ':'))
                    
                    logger.info(f"Updated node {node_name} with networking information")
                    updated_count += 1
                else:
                    logger.warning(f"No hostsubnet data found for node {node_name}")
                    
            except Exception as e:
                logger.error(f"Error processing node file {filename}: {e}")
    
    logger.info(f"Successfully updated {updated_count} node files with networking information")


# Mixin class for common DataFrame operations
class DataFrameMixin:
    """Mixin providing common DataFrame operations."""
    
    def _json_to_dataframe(self, content: str) -> pd.DataFrame:
        """Convert JSON content to DataFrame."""
        try:
            data_file = StringIO(content)
            pd_object = pd.read_json(data_file)
            return pd.DataFrame(pd_object)
        except Exception as e:
            logger.error(f"Failed to parse JSON content: {e}")
            return pd.DataFrame()


class FileProcessor(ABC, DataFrameMixin):
    """Abstract base class for processing different file types from must-gather."""
    
    @abstractmethod
    def can_process(self, filename: str) -> bool:
        """Check if this processor can handle the given filename."""
        pass
    
    @abstractmethod
    def process(self, content: str, filename: str) -> None:
        """Process the file content and display results."""
        pass


class ClusterVersionProcessor(FileProcessor):
    """Processor for cluster version configuration files."""
    
    def __init__(self):
        self.cluster_data = None  # Store cluster version data
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather cluster version YAML files
        return ("config.openshift.io/clusterversions" in filename and 
                 filename.endswith('.yaml') and 
                 "apirequestcounts" not in filename and 
                 "customresourcedefinitions" not in filename)
    
    def process(self, content: str, filename: str) -> None:
        try:
            # Handle both JSON and YAML content
            if filename.endswith('.yaml') or filename.endswith('.yml'):
                data = yaml.safe_load(content)
            else:
                # Try JSON first, then YAML
                try:
                    data = json.loads(content)
                except json.JSONDecodeError:
                    data = yaml.safe_load(content)
        except (json.JSONDecodeError, yaml.YAMLError) as e:
            logger.error(f"Error parsing file content for {filename}: {e}")
            return
        
        # Store the data for later use in comparisons
        self.cluster_data = data
        
        print(f"\n{'='*50}")
        print(f"🎯 CLUSTER VERSION INFORMATION")
        print(f"{'='*50}")
        
        # Extract key information
        cluster_id = data.get('spec', {}).get('clusterID', 'Unknown')
        # Check both spec.desiredUpdate.version and status.desired.version for desired version
        desired_version = data.get('spec', {}).get('desiredUpdate', {}).get('version')
        if not desired_version:
            desired_version = data.get('status', {}).get('desired', {}).get('version', 'Unknown')
        
        # Display basic cluster information
        basic_info = [
            ['Cluster ID', cluster_id],
            ['Desired Version', desired_version]
        ]
        
        print(f"\n📋 Cluster Information:")
        print(tabulate(basic_info, 
                     headers=['Property', 'Value'], 
                     showindex=False, tablefmt="grid"))
        
        # Find history entry for the desired version
        history = data.get('status', {}).get('history', [])
        
        if history and desired_version != 'Unknown':
            # Look for the history entry matching the desired version
            matching_history = None
            for entry in history:
                if entry.get('version') == desired_version:
                    matching_history = entry
                    break
            
            if matching_history:
                print(f"\n⏱️  Version History for {desired_version}:")
                
                started_time = matching_history.get('startedTime', 'Unknown')
                completion_time = matching_history.get('completionTime', 'Not completed')
                
                # Format timestamps if they exist
                if started_time != 'Unknown':
                    try:
                        from datetime import datetime
                        # Parse ISO format timestamp
                        started_dt = datetime.fromisoformat(started_time.replace('Z', '+00:00'))
                        started_time = started_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                    except:
                        pass  # Keep original format if parsing fails
                
                if completion_time != 'Not completed':
                    try:
                        from datetime import datetime
                        completion_dt = datetime.fromisoformat(completion_time.replace('Z', '+00:00'))
                        completion_time = completion_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                    except:
                        pass  # Keep original format if parsing fails
                
                version_history = [
                    ['Started Time', started_time],
                    ['Completion Time', completion_time],
                    ['State', matching_history.get('state', 'Unknown')],
                    ['Verified', matching_history.get('verified', 'Unknown')]
                ]
                
                print(tabulate(version_history, 
                             headers=['Timing', 'Value'], 
                             showindex=False, tablefmt="grid"))
                
                # Calculate duration if both times are available
                if (started_time != 'Unknown' and completion_time != 'Not completed' and 
                    'UTC' in started_time and 'UTC' in completion_time):
                    try:
                        from datetime import datetime
                        started_dt = datetime.strptime(started_time, '%Y-%m-%d %H:%M:%S UTC')
                        completion_dt = datetime.strptime(completion_time, '%Y-%m-%d %H:%M:%S UTC')
                        duration = completion_dt - started_dt
                        
                        # Convert to human readable format
                        total_seconds = int(duration.total_seconds())
                        hours = total_seconds // 3600
                        minutes = (total_seconds % 3600) // 60
                        seconds = total_seconds % 60
                        
                        if hours > 0:
                            duration_str = f"{hours}h {minutes}m {seconds}s"
                        elif minutes > 0:
                            duration_str = f"{minutes}m {seconds}s"
                        else:
                            duration_str = f"{seconds}s"
                        
                        print(f"\n💡 Update Duration: {duration_str}")
                    except:
                        pass  # Skip duration calculation if parsing fails
            else:
                print(f"\n⚠️  No history found for desired version {desired_version}")
                
                # Show the most recent history entry instead
                if history:
                    latest_entry = history[0]  # History is usually sorted with latest first
                    print(f"\n📊 Latest Version History:")
                    latest_history = [
                        ['Version', latest_entry.get('version', 'Unknown')],
                        ['State', latest_entry.get('state', 'Unknown')],
                        ['Started Time', latest_entry.get('startedTime', 'Unknown')],
                        ['Completion Time', latest_entry.get('completionTime', 'Not completed')]
                    ]
                    print(tabulate(latest_history, 
                                 headers=['Property', 'Value'], 
                                 showindex=False, tablefmt="grid"))
        else:
            print(f"\n⚠️  No version history available")
    
    def display_summary(self) -> None:
        """Display cluster version summary for comparison mode."""
        if not self.cluster_data:
            print("No cluster version data available")
            return
        
        data = self.cluster_data
        cluster_id = data.get('spec', {}).get('clusterID', 'Unknown')
        desired_version = data.get('spec', {}).get('desiredUpdate', {}).get('version')
        if not desired_version:
            desired_version = data.get('status', {}).get('desired', {}).get('version', 'Unknown')
        
        basic_info = [
            ['Cluster ID', cluster_id],
            ['Desired Version', desired_version]
        ]
        
        # Add version history if available
        history = data.get('status', {}).get('history', [])
        if history and desired_version != 'Unknown':
            matching_history = None
            for entry in history:
                if entry.get('version') == desired_version:
                    matching_history = entry
                    break
            
            if matching_history:
                started_time = matching_history.get('startedTime', 'Unknown')
                completion_time = matching_history.get('completionTime', 'Not completed')
                
                # Format timestamps
                if started_time != 'Unknown':
                    try:
                        from datetime import datetime
                        started_dt = datetime.fromisoformat(started_time.replace('Z', '+00:00'))
                        started_time = started_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                    except:
                        pass
                
                if completion_time != 'Not completed':
                    try:
                        from datetime import datetime
                        completion_dt = datetime.fromisoformat(completion_time.replace('Z', '+00:00'))
                        completion_time = completion_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                    except:
                        pass
                
                basic_info.append(['Started Time', started_time])
                basic_info.append(['Completion Time', completion_time])
                basic_info.append(['State', matching_history.get('state', 'Unknown')])
                basic_info.append(['Verified', str(matching_history.get('verified', 'Unknown'))])
        
        print(tabulate(basic_info, 
                     headers=['Property', 'Value'], 
                     showindex=False, tablefmt="grid"))


class NetworkProcessor(FileProcessor):
    """Processor for network configuration files."""
    
    def __init__(self):
        self.network_data = None  # Store network data
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather
        return (filename.endswith("/network.json") or 
                filename == "network.json")
    
    def process(self, content: str, filename: str) -> None:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Error parsing JSON content: {e}")
            return
        
        # Store the data for later use in comparisons
        self.network_data = data
        
        # Skip ClusterOperator resources - they don't contain network configuration
        if data.get('kind') == 'ClusterOperator':
            logger.info(f"Skipping ClusterOperator resource: {filename}")
            return
        
        print(f"\n{'='*50}")
        print(f"🌐 NETWORK CONFIGURATION")
        print(f"{'='*50}")
        
        # Extract network information from status
        status = data.get('status', {})
        
        # Cluster Network Information
        cluster_network = status.get('clusterNetwork', [])
        if cluster_network:
            print(f"\n📡 Cluster Network:")
            cluster_table = []
            for network in cluster_network:
                if isinstance(network, dict):
                    cidr = network.get('cidr', 'Unknown')
                    host_prefix = network.get('hostPrefix', 'Unknown')
                    cluster_table.append(['CIDR', cidr])
                    cluster_table.append(['Host Prefix', f"/{host_prefix}" if host_prefix != 'Unknown' else 'Unknown'])
                else:
                    # Handle case where it might be a simple string
                    cluster_table.append(['CIDR', str(network)])
            
            if cluster_table:
                print(tabulate(cluster_table, 
                             headers=['Property', 'Value'], 
                             showindex=False, tablefmt="grid"))
        else:
            print(f"\n📡 Cluster Network: No cluster network information available")
        
        # Service Network Information
        service_network = status.get('serviceNetwork', [])
        if service_network:
            print(f"\n🔧 Service Network:")
            service_table = []
            for i, network in enumerate(service_network, 1):
                service_table.append([f'Service Network {i}', network])
            
            print(tabulate(service_table, 
                         headers=['Network', 'CIDR'], 
                         showindex=False, tablefmt="grid"))
        else:
            print(f"\n🔧 Service Network: No service network information available")
        
        # Network Type Information
        network_type = status.get('networkType', 'Unknown')
        if network_type != 'Unknown':
            print(f"\n🏗️  Network Type:")
            type_table = [['Network Implementation', network_type]]
            
            # Add additional network type specific information if available
            if 'conditions' in status:
                conditions = status['conditions']
                if conditions and isinstance(conditions, list):
                    for condition in conditions:
                        if isinstance(condition, dict):
                            condition_type = condition.get('type', '')
                            condition_status = condition.get('status', '')
                            if condition_type and condition_status:
                                type_table.append([f'{condition_type} Status', condition_status])
            
            print(tabulate(type_table, 
                         headers=['Property', 'Value'], 
                         showindex=False, tablefmt="grid"))
        else:
            print(f"\n🏗️  Network Type: Unknown")
        
        # Additional network configuration details
        spec = data.get('spec', {})
        if spec:
            print(f"\n⚙️  Network Configuration Details:")
            config_table = []
            
            # External IP configuration
            external_ip = spec.get('externalIP', {})
            if external_ip:
                policy = external_ip.get('policy', {})
                if policy:
                    auto_assign_cidr = policy.get('allowedCIDRs', [])
                    reject_cidr = policy.get('rejectedCIDRs', [])
                    
                    if auto_assign_cidr:
                        config_table.append(['Allowed External IP CIDRs', ', '.join(auto_assign_cidr)])
                    if reject_cidr:
                        config_table.append(['Rejected External IP CIDRs', ', '.join(reject_cidr)])
            
            # Default network
            default_network = spec.get('defaultNetwork', {})
            if default_network:
                default_type = default_network.get('type', 'Unknown')
                config_table.append(['Default Network Type', default_type])
                
                # Type-specific configuration
                if default_type.lower() == 'openshiftsdn':
                    sdn_config = default_network.get('openshiftSDNConfig', {})
                    if sdn_config:
                        mode = sdn_config.get('mode', 'Unknown')
                        mtu = sdn_config.get('mtu', 'Unknown')
                        config_table.append(['SDN Mode', mode])
                        config_table.append(['MTU', str(mtu)])
                elif default_type.lower() == 'ovnkubernetes':
                    ovn_config = default_network.get('ovnKubernetesConfig', {})
                    if ovn_config:
                        mtu = ovn_config.get('mtu', 'Unknown')
                        gateway_config = ovn_config.get('gatewayConfig', {})
                        config_table.append(['MTU', str(mtu)])
                        if gateway_config:
                            routing_via_host = gateway_config.get('routingViaHost', False)
                            config_table.append(['Routing Via Host', str(routing_via_host)])
            
            if config_table:
                print(tabulate(config_table, 
                             headers=['Configuration', 'Value'], 
                             showindex=False, tablefmt="grid"))
            else:
                print("No additional configuration details available")
    
    def display_summary(self) -> None:
        """Display network summary for comparison mode."""
        if not self.network_data:
            print("No network data available")
            return
        
        data = self.network_data
        status = data.get('status', {})
        
        # Build a simple summary table
        summary_table = []
        
        # Cluster Network
        cluster_network = status.get('clusterNetwork', [])
        if cluster_network and len(cluster_network) > 0:
            network = cluster_network[0]
            if isinstance(network, dict):
                cidr = network.get('cidr', 'Unknown')
                host_prefix = network.get('hostPrefix', 'Unknown')
                summary_table.append(['Cluster CIDR', cidr])
                summary_table.append(['Host Prefix', f"/{host_prefix}" if host_prefix != 'Unknown' else 'Unknown'])
        
        # Service Network
        service_network = status.get('serviceNetwork', [])
        if service_network and len(service_network) > 0:
            summary_table.append(['Service Network', service_network[0]])
        
        # Network Type
        network_type = status.get('networkType', 'Unknown')
        summary_table.append(['Network Type', network_type])
        
        if summary_table:
            print(tabulate(summary_table, 
                         headers=['Property', 'Value'], 
                         showindex=False, tablefmt="grid"))
        else:
            print("No network information available")


class NodeProcessor(FileProcessor):
    """Processor for node configuration files."""
    
    def __init__(self):
        self.node_data = []  # Store node summary data for summary table
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather node YAML files
        return ((("cluster-scoped-resources/core/nodes/" in filename and filename.endswith('.yaml'))) and
                "logs" not in filename)
    
    def process(self, content: str, filename: str) -> None:
        try:
            # Handle YAML (must-gather) format
            if filename.endswith('.yaml') or filename.endswith('.yml'):
                data = yaml.safe_load(content)
            else:
                logger.error(f"Unsupported file format: {filename}")
                return
        except (json.JSONDecodeError, yaml.YAMLError) as e:
            logger.error(f"Error parsing file content for {filename}: {e}")
            return
        
        node_name = data.get('metadata', {}).get('name', 'Unknown')
        
        # Collect node data for summary table
        self._collect_node_summary_data(data)
        
        print(f"\n{'='*50}")
        print(f"NODE: {node_name}")
        print(f"{'='*50}")
        
        # Display node capacity information
        if 'status' in data:
            self._display_node_capacity(data['status'], node_name)
        
        # Display additional node details
        self._display_node_details(data, node_name)
        
        # Display networking information (HostIP)
        self._display_networking_info(data, node_name)
        
        # Display node conditions
        if 'status' in data and 'conditions' in data['status']:
            print(f"\n🔍 Node Conditions:")
            conditions_df = pd.DataFrame(data['status']['conditions'])
            if not conditions_df.empty and len(conditions_df.columns) > 5:
                print(tabulate(conditions_df.iloc[:, [0, 5]], headers=['Condition', 'Message'], showindex=False, tablefmt="pretty"))
        else:
            print("No status conditions found for this node.")

    def _display_node_capacity(self, status_data: dict, node_name: str) -> None:
        """Display node capacity and allocatable resources."""
        capacity_info = []
        
        # Extract capacity information
        capacity = status_data.get('capacity', {})
        allocatable = status_data.get('allocatable', {})
        
        if capacity or allocatable:
            print(f"\n💾 Node Resource Capacity:")
            
            # CPU Information
            cpu_capacity = capacity.get('cpu', 'Unknown')
            cpu_allocatable = allocatable.get('cpu', 'Unknown')
            cpu_capacity_formatted = self._format_cpu_resource(cpu_capacity)
            cpu_allocatable_formatted = self._format_cpu_resource(cpu_allocatable)
            
            capacity_info.append(['CPU Capacity', cpu_capacity_formatted])
            capacity_info.append(['CPU Allocatable', cpu_allocatable_formatted])
            
            # Memory Information
            memory_capacity = capacity.get('memory', 'Unknown')
            memory_allocatable = allocatable.get('memory', 'Unknown')
            memory_capacity_formatted = self._format_memory_resource(memory_capacity)
            memory_allocatable_formatted = self._format_memory_resource(memory_allocatable)
            
            capacity_info.append(['Memory Capacity', memory_capacity_formatted])
            capacity_info.append(['Memory Allocatable', memory_allocatable_formatted])
            
            # Pod Information
            pods_capacity = capacity.get('pods', 'Unknown')
            capacity_info.append(['Max Pods', f"{pods_capacity} pods"])
            
            # Ephemeral Storage (if available)
            ephemeral_capacity = capacity.get('ephemeral-storage', '')
            if ephemeral_capacity:
                ephemeral_formatted = self._format_memory_resource(ephemeral_capacity)
                capacity_info.append(['Ephemeral Storage', ephemeral_formatted])
            
            # Display the capacity table
            if capacity_info:
                print(tabulate(capacity_info, 
                             headers=['Resource', 'Capacity'], 
                             showindex=False, tablefmt="grid"))
                
                # Calculate utilization if both capacity and allocatable are available
                if cpu_capacity != 'Unknown' and cpu_allocatable != 'Unknown':
                    try:
                        cpu_cap_val = self._parse_cpu_value(cpu_capacity)
                        cpu_alloc_val = self._parse_cpu_value(cpu_allocatable)
                        if cpu_cap_val > 0:
                            cpu_utilization = ((cpu_cap_val - cpu_alloc_val) / cpu_cap_val) * 100
                            print(f"\n📊 Resource Allocation:")
                            print(f"   CPU Reserved: {cpu_utilization:.1f}% of total capacity")
                    except:
                        pass  # Skip calculation if parsing fails
        else:
            print("No capacity information available for this node.")

    def _format_cpu_resource(self, cpu_value: str) -> str:
        """Format CPU resource value for display."""
        if cpu_value == 'Unknown' or not cpu_value:
            return 'Unknown'
        
        try:
            # Handle millicores (e.g., "1000m" = 1 core)
            if cpu_value.endswith('m'):
                millicores = int(cpu_value[:-1])
                cores = millicores / 1000
                return f"{cores:.2f} cores ({millicores}m)"
            else:
                # Assume it's already in cores
                cores = float(cpu_value)
                return f"{cores:.2f} cores"
        except:
            return f"{cpu_value} (raw)"

    def _parse_cpu_value(self, cpu_value: str) -> float:
        """Parse CPU value to numeric for calculations."""
        if cpu_value.endswith('m'):
            return int(cpu_value[:-1]) / 1000
        else:
            return float(cpu_value)

    def _format_memory_resource(self, memory_value: str) -> str:
        """Format memory resource value for display."""
        if memory_value == 'Unknown' or not memory_value:
            return 'Unknown'
        
        try:
            # Parse memory value with units (Ki, Mi, Gi, etc.)
            value = memory_value.rstrip('Ki').rstrip('Mi').rstrip('Gi').rstrip('Ti')
            
            if memory_value.endswith('Ki'):
                # Kibibytes
                kb = int(value)
                mb = kb / 1024
                gb = mb / 1024
                if gb >= 1:
                    return f"{gb:.2f} GB ({kb:,} Ki)"
                else:
                    return f"{mb:.1f} MB ({kb:,} Ki)"
            elif memory_value.endswith('Mi'):
                # Mebibytes
                mb = int(value)
                gb = mb / 1024
                if gb >= 1:
                    return f"{gb:.2f} GB ({mb:,} Mi)"
                else:
                    return f"{mb:,} MB"
            elif memory_value.endswith('Gi'):
                # Gibibytes
                gb = int(value)
                return f"{gb:,} GB"
            elif memory_value.endswith('Ti'):
                # Tebibytes
                tb = int(value)
                return f"{tb:,} TB"
            else:
                # Assume bytes
                bytes_val = int(value)
                gb = bytes_val / (1024 ** 3)
                mb = bytes_val / (1024 ** 2)
                if gb >= 1:
                    return f"{gb:.2f} GB ({bytes_val:,} bytes)"
                else:
                    return f"{mb:.1f} MB ({bytes_val:,} bytes)"
        except:
            return f"{memory_value} (raw)"

    def _display_node_details(self, data: dict, node_name: str) -> None:
        """Display additional node details like instance type, OS info, and kernel version."""
        details_info = []
        
        # Extract metadata labels
        metadata = data.get('metadata', {})
        labels = metadata.get('labels', {})
        
        # Instance Type
        instance_type = labels.get('node.kubernetes.io/instance-type', 'Unknown')
        details_info.append(['Instance Type', instance_type])
        
        # OS ID
        os_id = labels.get('node.openshift.io/os_id', 'Unknown')
        details_info.append(['OS ID', os_id])
        
        # Extract status nodeinfo
        status = data.get('status', {})
        nodeinfo = status.get('nodeInfo', {})
        
        # Kernel Version
        kernel_version = nodeinfo.get('kernelVersion', 'Unknown')
        details_info.append(['Kernel Version', kernel_version])
        
        # OS Image - extract numeric version part
        os_image = nodeinfo.get('osImage', 'Unknown')
        os_version = self._extract_os_version(os_image)
        details_info.append(['OS Version', os_version])
        
        # Display the details table
        if details_info:
            print(f"\n🖥️  Node Details:")
            print(tabulate(details_info,
                         headers=['Property', 'Value'],
                         showindex=False, tablefmt="grid"))

    def _extract_os_version(self, os_image: str) -> str:
        """Extract the numeric version from osImage string."""
        if os_image == 'Unknown' or not os_image:
            return 'Unknown'
        
        import re
        # Look for version patterns like "4.16.23", "9.4", etc.
        version_match = re.search(r'(\d+\.[\d\.]+)', os_image)
        if version_match:
            return version_match.group(1)
        
        # If no version pattern found, return the original string
        return os_image

    def _collect_node_summary_data(self, data: dict) -> None:
        """Collect node data for summary table."""
        # Extract basic info
        metadata = data.get('metadata', {})
        node_name = metadata.get('name', 'Unknown')
        labels = metadata.get('labels', {})
        
        # Extract status info
        status = data.get('status', {})
        capacity = status.get('capacity', {})
        allocatable = status.get('allocatable', {})
        nodeinfo = status.get('nodeInfo', {})
        
        # Calculate CPU allocatable (in cores)
        cpu_allocatable_raw = allocatable.get('cpu', '0')
        try:
            if cpu_allocatable_raw.endswith('m'):
                cpu_allocatable = int(cpu_allocatable_raw[:-1]) / 1000
            else:
                cpu_allocatable = float(cpu_allocatable_raw)
        except:
            cpu_allocatable = 0
        
        # Calculate Memory allocatable (in GB)
        memory_allocatable_raw = allocatable.get('memory', '0Ki')
        try:
            if memory_allocatable_raw.endswith('Ki'):
                memory_kb = int(memory_allocatable_raw[:-2])
                memory_allocatable = memory_kb / (1024 * 1024)  # Convert to GB
            else:
                memory_allocatable = 0
        except:
            memory_allocatable = 0
        
        # Calculate resource allocation percentage
        cpu_capacity_raw = capacity.get('cpu', '0')
        try:
            if cpu_capacity_raw.endswith('m'):
                cpu_capacity = int(cpu_capacity_raw[:-1]) / 1000
            else:
                cpu_capacity = float(cpu_capacity_raw)
            
            if cpu_capacity > 0:
                cpu_allocation_pct = ((cpu_capacity - cpu_allocatable) / cpu_capacity) * 100
            else:
                cpu_allocation_pct = 0
        except:
            cpu_allocation_pct = 0
        
        # Extract other details
        instance_type = labels.get('node.kubernetes.io/instance-type', 'Unknown')
        os_id = labels.get('node.openshift.io/os_id', 'Unknown')
        kernel_version = nodeinfo.get('kernelVersion', 'Unknown')
        os_image = nodeinfo.get('osImage', 'Unknown')
        os_version = self._extract_os_version(os_image)
        
        # Extract Host IP
        host_ip = 'Unknown'
        # First try hostsubnet info (from merged data)
        if 'networking' in data and 'hostSubnet' in data['networking']:
            host_ip = data['networking']['hostSubnet'].get('hostIP', 'Unknown')
        else:
            # Fallback to status.addresses
            addresses = status.get('addresses', [])
            for address in addresses:
                if address.get('type') == 'InternalIP':
                    host_ip = address.get('address', 'Unknown')
                    break
        
        # Extract ready status from conditions
        ready_status = 'Unknown'
        conditions = status.get('conditions', [])
        for condition in conditions:
            if condition.get('type') == 'Ready':
                ready_status = condition.get('status', 'Unknown')
                break
        
        # Calculate CPU and Memory capacity
        cpu_capacity_raw = capacity.get('cpu', '0')
        try:
            if cpu_capacity_raw.endswith('m'):
                cpu_capacity = int(cpu_capacity_raw[:-1]) / 1000
            else:
                cpu_capacity = float(cpu_capacity_raw)
        except:
            cpu_capacity = 0
        
        memory_capacity_raw = capacity.get('memory', '0Ki')
        try:
            if memory_capacity_raw.endswith('Ki'):
                memory_kb = int(memory_capacity_raw[:-2])
                memory_capacity = memory_kb / (1024 * 1024)  # Convert to GB
            else:
                memory_capacity = 0
        except:
            memory_capacity = 0
        
        # Store the collected data
        node_summary = {
            'node_name': node_name,
            'cpu_allocatable': cpu_allocatable,
            'cpu_capacity': cpu_capacity,
            'memory_allocatable': memory_allocatable,
            'memory_capacity': memory_capacity,
            'instance_type': instance_type,
            'os_id': os_id,
            'os_version': os_version,
            'kernel_version': kernel_version,
            'host_ip': host_ip,
            'ready': ready_status,
            'resource_allocation_pct': cpu_allocation_pct
        }
        
        self.node_data.append(node_summary)

    def get_node_summary_data(self) -> List[Dict[str, Any]]:
        """Return collected node summary data."""
        return self.node_data

    def _display_networking_info(self, df: dict, node_name: str) -> None:
        """Display node networking information including HostIP."""
        networking_info = []
        
        # Check if networking information exists (from merged hostsubnet data)
        if 'networking' in df and 'hostSubnet' in df['networking']:
            hostsubnet = df['networking']['hostSubnet']
            host_ip = hostsubnet.get('hostIP', 'Unknown')
            subnet = hostsubnet.get('subnet', 'Unknown')
            
            networking_info.append(['Host IP', host_ip])
            networking_info.append(['Pod Subnet', subnet])
        
        # Also get IP from status.addresses if available (fallback)
        if 'status' in df and 'addresses' in df['status']:
            for address in df['status']['addresses']:
                if address.get('type') == 'InternalIP':
                    # Only add this if we don't already have it from hostsubnet
                    if not networking_info:
                        networking_info.append(['Host IP', address.get('address', 'Unknown')])
                    break
        
        # Display networking information
        if networking_info:
            print(f"\n🌐 Node Networking:")
            print(tabulate(networking_info, 
                         headers=['Network Property', 'Value'], 
                         showindex=False, tablefmt="grid"))
        else:
            print("\n🌐 Node Networking: No networking information available")


class MachineConfigPoolProcessor(FileProcessor):
    """Processor for machine config pool files."""
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather machine config pools files
        return "machineconfigpools" in filename and filename.endswith('.json')
    
    def process(self, content: str, filename: str) -> None:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Error parsing JSON content: {e}")
            return
        
        pool_name = data.get('metadata', {}).get('name', 'Unknown')
        
        print(f"\n{'='*50}")
        print(f"MACHINE CONFIG POOL: {pool_name}")
        print(f"{'='*50}")
        
        if 'status' in data:
            status = data['status']
            display_data = [
                ["MachineCount", status.get('machineCount', 'N/A')],
                ["Ready Machine Count", status.get('readyMachineCount', 'N/A')],
                ["Updated Machine Count", status.get('updatedMachineCount', 'N/A')],
                ["Degraded Machine Count", status.get('degradedMachineCount', 'N/A')]
            ]
            print(tabulate(display_data, headers=["Metric", "Value"], showindex=False, tablefmt="pretty"))


class MetricsProcessor(FileProcessor):
    """Processor for metrics files."""
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather metrics files (text format)
        # Note: JSON monitoring files from must-gather are handled by MustGatherInfoProcessor
        return (filename.endswith("/metrics") or 
                filename == "metrics")
    
    def process(self, content: str, filename: str) -> None:
        print(f"\n{'='*50}")
        print(f"METRICS: {Path(filename).name}")
        print(f"{'='*50}")
        
        metrics = self._parse_metrics(content)
        
        if not metrics:
            print("No metrics found in this file.")
            return
        
        print(f"Found {len(metrics)} metric types:")
        for metric_type, data_points in metrics.items():
            print(f"  - {metric_type}: {len(data_points)} data points")
        
        # Process specific metrics
        if 'ALERTS' in metrics:
            self._process_alerts(metrics['ALERTS'])
        
        if 'namespace:container_cpu_usage:sum' in metrics:
            self._process_cpu_metrics(metrics['namespace:container_cpu_usage:sum'])
        
        if 'namespace:container_memory_usage_bytes:sum' in metrics:
            self._process_memory_metrics(metrics['namespace:container_memory_usage_bytes:sum'])
        
        if 'etcd_server_slow_apply_total' in metrics or 'etcd_server_slow_read_indexes_total' in metrics:
            self._process_etcd_metrics(metrics)
        
        if 'virt_platform' in metrics:
            self._process_virtualization_metrics(metrics['virt_platform'])
        
        if 'haproxy_exporter_server_threshold' in metrics:
            self._process_haproxy_metrics(metrics['haproxy_exporter_server_threshold'])

    def _process_alerts(self, alerts_data: List[Dict[str, Any]]) -> None:
        """Process and display alerts data."""
        if not alerts_data:
            return
        
        print(f"\n🚨 ALERTS FOUND ({len(alerts_data)} alerts):")
        alert_table = []
        for alert in alerts_data:
            alert_table.append([
                alert.get('alertname', 'Unknown'),
                alert.get('severity', 'Unknown'),
                alert.get('dataValue', 'Unknown'),
                self._format_timestamp(alert.get('timestamp', 'Unknown'))
            ])
        
        if alert_table:
            print(tabulate(alert_table, 
                         headers=['Alert Name', 'Severity', 'Value', 'Timestamp'], 
                         showindex=False, tablefmt="grid"))

    def _process_cpu_metrics(self, cpu_data: List[Dict[str, Any]]) -> None:
        """Process and display CPU usage metrics by namespace."""
        if not cpu_data:
            return
        
        print(f"\n📊 CPU USAGE BY NAMESPACE ({len(cpu_data)} namespaces):")
        
        # Sort by CPU usage (descending) and get top consumers
        sorted_cpu = sorted(cpu_data, key=lambda x: float(x.get('dataValue', 0)), reverse=True)
        
        cpu_table = []
        total_cpu = 0
        
        for i, cpu_metric in enumerate(sorted_cpu[:15]):  # Show top 15
            namespace = cpu_metric.get('namespace', 'Unknown')
            cpu_value = float(cpu_metric.get('dataValue', 0))
            total_cpu += cpu_value
            
            # Convert to more readable format (cores)
            cpu_cores = cpu_value
            cpu_table.append([
                i + 1,
                namespace[:35],  # Truncate long namespace names
                f"{cpu_cores:.3f}",
                self._format_timestamp(cpu_metric.get('timestamp', 'Unknown'))
            ])
        
        if cpu_table:
            print(tabulate(cpu_table, 
                         headers=['Rank', 'Namespace', 'CPU Cores', 'Last Updated'], 
                         showindex=False, tablefmt="grid"))
            print(f"\n💡 Total CPU Usage (top 15): {total_cpu:.3f} cores")
            if len(cpu_data) > 15:
                print(f"   Showing top 15 of {len(cpu_data)} namespaces")

    def _process_memory_metrics(self, memory_data: List[Dict[str, Any]]) -> None:
        """Process and display memory usage metrics by namespace."""
        if not memory_data:
            return
        
        print(f"\n🧠 MEMORY USAGE BY NAMESPACE ({len(memory_data)} namespaces):")
        
        # Sort by memory usage (descending) and get top consumers
        sorted_memory = sorted(memory_data, key=lambda x: float(x.get('dataValue', 0)), reverse=True)
        
        memory_table = []
        total_memory = 0
        
        for i, memory_metric in enumerate(sorted_memory[:15]):  # Show top 15
            namespace = memory_metric.get('namespace', 'Unknown')
            memory_bytes = float(memory_metric.get('dataValue', 0))
            total_memory += memory_bytes
            
            # Convert bytes to more readable format
            memory_mb = memory_bytes / (1024 * 1024)
            memory_gb = memory_bytes / (1024 * 1024 * 1024)
            
            if memory_gb >= 1:
                memory_display = f"{memory_gb:.2f} GB"
            else:
                memory_display = f"{memory_mb:.1f} MB"
            
            memory_table.append([
                i + 1,
                namespace[:35],  # Truncate long namespace names
                memory_display,
                self._format_timestamp(memory_metric.get('timestamp', 'Unknown'))
            ])
        
        if memory_table:
            print(tabulate(memory_table, 
                         headers=['Rank', 'Namespace', 'Memory Usage', 'Last Updated'], 
                         showindex=False, tablefmt="grid"))
            
            # Show total in GB
            total_gb = total_memory / (1024 * 1024 * 1024)
            print(f"\n💡 Total Memory Usage (top 15): {total_gb:.2f} GB")
            if len(memory_data) > 15:
                print(f"   Showing top 15 of {len(memory_data)} namespaces")

    def _process_etcd_metrics(self, metrics: Dict[str, List[Dict[str, Any]]]) -> None:
        """Process and display etcd performance metrics."""
        print(f"\n🔧 ETCD PERFORMANCE METRICS:")
        
        # Process slow apply metrics
        if 'etcd_server_slow_apply_total' in metrics:
            slow_apply_data = metrics['etcd_server_slow_apply_total']
            print(f"\n⚠️  Slow Apply Operations ({len(slow_apply_data)} instances):")
            
            apply_table = []
            total_slow_applies = 0
            
            for apply_metric in slow_apply_data:
                instance = apply_metric.get('instance', 'Unknown')
                job = apply_metric.get('job', 'Unknown')
                value = float(apply_metric.get('dataValue', 0))
                total_slow_applies += value
                
                apply_table.append([
                    instance.split(':')[0] if ':' in instance else instance,  # Remove port
                    job,
                    f"{int(value)}",
                    self._format_timestamp(apply_metric.get('timestamp', 'Unknown'))
                ])
            
            if apply_table:
                print(tabulate(apply_table,
                             headers=['Instance', 'Job', 'Slow Applies', 'Last Updated'],
                             showindex=False, tablefmt="grid"))
                print(f"💡 Total Slow Apply Operations: {int(total_slow_applies)}")
        
        # Process slow read indexes metrics
        if 'etcd_server_slow_read_indexes_total' in metrics:
            slow_read_data = metrics['etcd_server_slow_read_indexes_total']
            print(f"\n📖 Slow Read Index Operations ({len(slow_read_data)} instances):")
            
            read_table = []
            total_slow_reads = 0
            
            for read_metric in slow_read_data:
                instance = read_metric.get('instance', 'Unknown')
                job = read_metric.get('job', 'Unknown')
                value = float(read_metric.get('dataValue', 0))
                total_slow_reads += value
                
                read_table.append([
                    instance.split(':')[0] if ':' in instance else instance,  # Remove port
                    job,
                    f"{int(value)}",
                    self._format_timestamp(read_metric.get('timestamp', 'Unknown'))
                ])
            
            if read_table:
                print(tabulate(read_table,
                             headers=['Instance', 'Job', 'Slow Reads', 'Last Updated'],
                             showindex=False, tablefmt="grid"))
                print(f"💡 Total Slow Read Operations: {int(total_slow_reads)}")
        
        # Performance assessment
        if 'etcd_server_slow_apply_total' in metrics and 'etcd_server_slow_read_indexes_total' in metrics:
            slow_applies = sum(float(m.get('dataValue', 0)) for m in metrics['etcd_server_slow_apply_total'])
            slow_reads = sum(float(m.get('dataValue', 0)) for m in metrics['etcd_server_slow_read_indexes_total'])
            
            print(f"\n📊 ETCD Performance Summary:")
            if slow_applies == 0 and slow_reads == 0:
                print("✅ Excellent - No slow operations detected")
            elif slow_applies < 10 and slow_reads < 10:
                print("✅ Good - Minimal slow operations")
            elif slow_applies < 50 and slow_reads < 50:
                print("⚠️  Warning - Moderate slow operations detected")
            else:
                print("🚨 Critical - High number of slow operations detected")

    def _process_virtualization_metrics(self, virt_data: List[Dict[str, Any]]) -> None:
        """Process and display virtualization platform metrics."""
        if not virt_data:
            return
        
        print(f"\n🖥️  VIRTUALIZATION PLATFORM ({len(virt_data)} instances):")
        
        # Group by platform type
        platform_counts = {}
        platform_details = []
        
        for virt_metric in virt_data:
            platform = virt_metric.get('type', 'Unknown')
            instance = virt_metric.get('instance', 'Unknown')
            value = virt_metric.get('dataValue', 'Unknown')
            
            # Count platforms
            if platform not in platform_counts:
                platform_counts[platform] = 0
            platform_counts[platform] += 1
            
            platform_details.append([
                instance.split(':')[0] if ':' in instance else instance,
                platform,
                value,
                self._format_timestamp(virt_metric.get('timestamp', 'Unknown'))
            ])
        
        # Display platform summary
        if platform_counts:
            print("\n📊 Platform Distribution:")
            platform_summary = [[platform, count] for platform, count in platform_counts.items()]
            print(tabulate(platform_summary,
                         headers=['Platform Type', 'Instance Count'],
                         showindex=False, tablefmt="pretty"))
        
        # Display detailed breakdown
        if platform_details:
            print(f"\n🔍 Detailed Platform Information:")
            print(tabulate(platform_details,
                         headers=['Instance', 'Platform', 'Value', 'Last Updated'],
                         showindex=False, tablefmt="grid"))

    def _process_haproxy_metrics(self, haproxy_data: List[Dict[str, Any]]) -> None:
        """Process and display HAProxy load balancer metrics."""
        if not haproxy_data:
            return
        
        print(f"\n⚖️  HAPROXY LOAD BALANCER METRICS ({len(haproxy_data)} thresholds):")
        
        haproxy_table = []
        
        for haproxy_metric in haproxy_data:
            instance = haproxy_metric.get('instance', 'Unknown')
            job = haproxy_metric.get('job', 'Unknown')
            server = haproxy_metric.get('server', 'Unknown')
            threshold_value = float(haproxy_metric.get('dataValue', 0))
            
            # Determine status based on threshold
            if threshold_value == 0:
                status = "🟢 OK"
            elif threshold_value < 50:
                status = "🟡 Warning"
            else:
                status = "🔴 Critical"
            
            # Convert POSIX timestamp to human-readable format
            timestamp = haproxy_metric.get('timestamp', 'Unknown')
            formatted_timestamp = self._format_timestamp(timestamp)
            
            haproxy_table.append([
                instance.split(':')[0] if ':' in instance else instance,
                server[:25],  # Truncate long server names
                f"{threshold_value:.1f}%",
                status,
                formatted_timestamp
            ])
        
        if haproxy_table:
            # Sort by threshold value (descending)
            haproxy_table.sort(key=lambda x: float(x[2].replace('%', '')), reverse=True)
            
            print(tabulate(haproxy_table,
                         headers=['Instance', 'Server', 'Threshold', 'Status', 'Last Updated'],
                         showindex=False, tablefmt="grid"))
            
            # Summary statistics
            threshold_values = [float(m.get('dataValue', 0)) for m in haproxy_data]
            avg_threshold = sum(threshold_values) / len(threshold_values) if threshold_values else 0
            max_threshold = max(threshold_values) if threshold_values else 0
            
            print(f"\n💡 HAProxy Summary:")
            print(f"   Average Threshold: {avg_threshold:.1f}%")
            print(f"   Maximum Threshold: {max_threshold:.1f}%")
            
            if max_threshold > 80:
                print("   🚨 Alert: High threshold detected - check load balancer capacity")
            elif max_threshold > 50:
                print("   ⚠️  Warning: Elevated thresholds - monitor closely")
            else:
                print("   ✅ All thresholds within normal range")

    def _parse_metrics(self, content: str) -> Dict[str, List[Dict[str, Any]]]:
        """Parse metrics content into structured data."""
        lines = content.splitlines()
        metrics = {}
        
        for line in lines:
            line_match = re.search(r"^(.*?)\{(.*?)\}\s+(\S+)\s+(\S+)$", line.strip())
            if line_match:
                data_type = line_match.group(1)
                if data_type not in metrics:
                    metrics[data_type] = []

                params = line_match.group(2)
                dict_data = {}
                
                for param in params.split(','):
                    if '=' in param:
                        key, value = param.split('=', 1)
                        dict_data[key.strip()] = value.strip().replace('"', '')
                
                dict_data['dataValue'] = line_match.group(3)
                dict_data['timestamp'] = line_match.group(4)
                metrics[data_type].append(dict_data)
        
        return metrics

    def _format_timestamp(self, timestamp: str) -> str:
        """Convert POSIX timestamp to human-readable format."""
        if timestamp == 'Unknown' or not timestamp:
            return 'Unknown'
        
        try:
            from datetime import datetime
            # Convert POSIX timestamp to datetime
            timestamp_float = float(timestamp)
            
            # Check if timestamp is in milliseconds (likely if > year 2038)
            # Timestamps after year 2038 in seconds would be > 2147483647
            if timestamp_float > 2147483647:
                # Convert milliseconds to seconds
                timestamp_float = timestamp_float / 1000
            
            dt = datetime.fromtimestamp(timestamp_float)
            return dt.strftime('%Y-%m-%d %H:%M:%S')
        except (ValueError, TypeError):
            # If conversion fails, return the original timestamp
            return timestamp


class InfrastructureProcessor(FileProcessor):
    """Processor for infrastructure configuration files."""
    
    def __init__(self):
        self.infrastructure_data = None  # Store infrastructure data
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather infrastructure files
        return "infrastructure" in filename and filename.endswith('.json')
    
    def process(self, content: str, filename: str) -> None:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Error parsing JSON content: {e}")
            return
        
        # Store the data for later use in comparisons
        self.infrastructure_data = data
        
        infra_name = data.get('metadata', {}).get('name', 'Unknown')
        
        print(f"\n{'='*50}")
        print(f"INFRASTRUCTURE: {infra_name}")
        print(f"{'='*50}")
        
        if 'status' in data:
            status = data['status']
            display_data = [
                ["Infrastructure Name", status.get('infrastructureName', 'N/A')],
                ["Platform", status.get('platform', 'N/A')],
                ["API Server URL", status.get('apiServerURL', 'N/A')],
                ["Control Plane Topology", status.get('controlPlaneTopology', 'N/A')],
                ["Infrastructure Topology", status.get('infrastructureTopology', 'N/A')],
                ["Platform Status", status.get('platformStatus', {}).get('type', 'N/A')]
            ]
            print(tabulate(display_data, headers=["Property", "Value"], showindex=False, tablefmt="pretty"))
    
    def display_summary(self) -> None:
        """Display infrastructure summary for comparison mode."""
        if not self.infrastructure_data:
            print("No infrastructure data available")
            return
        
        data = self.infrastructure_data
        if 'status' in data:
            status = data['status']
            display_data = [
                ["Infrastructure Name", status.get('infrastructureName', 'N/A')],
                ["Platform", status.get('platform', 'N/A')],
                ["API Server URL", status.get('apiServerURL', 'N/A')],
                ["Control Plane Topology", status.get('controlPlaneTopology', 'N/A')],
                ["Infrastructure Topology", status.get('infrastructureTopology', 'N/A')],
                ["Platform Status", status.get('platformStatus', {}).get('type', 'N/A')]
            ]
            print(tabulate(display_data, headers=["Property", "Value"], showindex=False, tablefmt="grid"))
        else:
            print("No infrastructure status available")


class OLMOperatorsProcessor(FileProcessor):
    """Processor for OLM operators files."""
    
    def __init__(self):
        self.csv_data = []  # Store ClusterServiceVersion data for summary
        self.olm_config_data = None
        self.operator_groups_data = []
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather OLM files: ClusterServiceVersions, OLMConfigs, OperatorGroups
        return (("olm_operators" in filename and filename.endswith('.json')) or
                ("clusterserviceversions" in filename and filename.endswith('.yaml')) or
                ("olmconfigs" in filename and filename.endswith('.yaml')) or
                ("operatorgroups" in filename and filename.endswith('.yaml')))
    
    def process(self, content: str, filename: str) -> None:
        try:
            # Handle both JSON and YAML formats
            if filename.endswith('.json'):
                data = json.loads(content)
            elif filename.endswith('.yaml') or filename.endswith('.yml'):
                data = yaml.safe_load(content)
            else:
                logger.error(f"Unsupported file format: {filename}")
                return
        except (json.JSONDecodeError, yaml.YAMLError) as e:
            logger.error(f"Error parsing file content for {filename}: {e}")
            return
        
        # Determine the type of OLM file and process accordingly
        if "clusterserviceversions" in filename:
            self._process_cluster_service_version(data, filename)
        elif "olmconfigs" in filename:
            self._process_olm_config(data, filename)
        elif "operatorgroups" in filename:
            self._process_operator_group(data, filename)
        else:
            # Legacy olm_operators.json format
            self._process_legacy_olm_operators(data, filename)
    
    def _process_cluster_service_version(self, data: dict, filename: str) -> None:
        """Process individual ClusterServiceVersion files."""
        if data and isinstance(data, dict) and data.get('kind') == 'ClusterServiceVersion':
            # Collect CSV data for summary
            csv_info = {
                'name': data.get('metadata', {}).get('name', 'Unknown'),
                'namespace': data.get('metadata', {}).get('namespace', 'Unknown'),
                'version': data.get('spec', {}).get('version', 'Unknown'),
                'phase': data.get('status', {}).get('phase', 'Unknown'),
                'display_name': data.get('spec', {}).get('displayName', 'Unknown'),
                'description': data.get('spec', {}).get('description', ''),
                'creation_timestamp': data.get('metadata', {}).get('creationTimestamp', 'Unknown'),
                'replaces': data.get('spec', {}).get('replaces', '')
            }
            self.csv_data.append(csv_info)
    
    def _process_olm_config(self, data: dict, filename: str) -> None:
        """Process OLMConfig files."""
        if data and isinstance(data, dict) and data.get('kind') == 'OLMConfig':
            self.olm_config_data = {
                'name': data.get('metadata', {}).get('name', 'Unknown'),
                'creation_timestamp': data.get('metadata', {}).get('creationTimestamp', 'Unknown'),
                'conditions': data.get('status', {}).get('conditions', [])
            }
            
            print(f"\n{'='*50}")
            print(f"OLM CONFIGURATION")
            print(f"{'='*50}")
            
            print(f"\n⚙️ OLM Config: {self.olm_config_data['name']}")
            print(f"   📅 Created: {self.olm_config_data['creation_timestamp']}")
            
            if self.olm_config_data['conditions']:
                print(f"\n📊 OLM Status Conditions:")
                conditions_table = []
                for condition in self.olm_config_data['conditions']:
                    status_icon = "✅" if condition.get('status') == "True" else "❌" if condition.get('status') == "False" else "⚠️"
                    conditions_table.append([
                        condition.get('type', 'Unknown'),
                        f"{status_icon} {condition.get('status', 'Unknown')}",
                        condition.get('reason', 'Unknown'),
                        condition.get('message', 'Unknown')
                    ])
                
                if conditions_table:
                    print(tabulate(conditions_table,
                                 headers=['Condition Type', 'Status', 'Reason', 'Message'],
                                 showindex=False, tablefmt="grid"))
    
    def _process_operator_group(self, data: dict, filename: str) -> None:
        """Process OperatorGroup files."""
        if data and isinstance(data, dict) and data.get('kind') == 'OperatorGroup':
            group_info = {
                'name': data.get('metadata', {}).get('name', 'Unknown'),
                'namespace': data.get('metadata', {}).get('namespace', 'Unknown'),
                'target_namespaces': data.get('spec', {}).get('targetNamespaces', []),
                'upgrade_strategy': data.get('spec', {}).get('upgradeStrategy', 'Unknown'),
                'provided_apis': data.get('metadata', {}).get('annotations', {}).get('olm.providedAPIs', '')
            }
            self.operator_groups_data.append(group_info)
    
    def _process_legacy_olm_operators(self, data, filename: str) -> None:
        """Process legacy olm_operators.json format."""
        print(f"\n{'='*50}")
        print("OLM MANAGED OPERATORS")
        print(f"{'='*50}")
        
        # Handle both list and dict formats
        if isinstance(data, list):
            operators_list = data
        elif isinstance(data, dict) and 'items' in data:
            operators_list = data['items']
        else:
            print("No operators found.")
            return
        
        if not operators_list:
            print("No operators found.")
            return
        
        # Extract operator information
        operators_data = []
        for operator in operators_list:
            if isinstance(operator, dict):
                operators_data.append([
                    operator.get('displayName', operator.get('metadata', {}).get('name', 'N/A')),
                    operator.get('name', operator.get('metadata', {}).get('name', 'N/A')),
                    operator.get('version', 'N/A')
                ])
        
        if operators_data:
            print(tabulate(operators_data, 
                         headers=['Display Name', 'Name', 'Version'], 
                         showindex=False, tablefmt="grid", 
                         maxcolwidths=[30, 30, 15]))
    
    def display_summary(self) -> None:
        """Display a comprehensive summary of all OLM information."""
        if not self.csv_data and not self.operator_groups_data:
            return
        
        print(f"\n{'='*50}")
        print(f"📦 OLM OPERATORS SUMMARY")
        print(f"{'='*50}")
        
        if self.csv_data:
            # Count operators by namespace for summary
            namespace_groups = {}
            for csv in self.csv_data:
                ns = csv['namespace']
                namespace_groups[ns] = namespace_groups.get(ns, 0) + 1
            
            total_operators = len(self.csv_data)
            print(f"\n📊 Total Installed Operators: {total_operators}")
            print(f"📊 Namespaces with Operators: {len(namespace_groups)}")
            
            # Show consolidated table with all operators
            print(f"\n🗃️ All Operators:")
            operators_table = []
            for op in sorted(self.csv_data, key=lambda x: (x['namespace'], x['name'])):  # Sort by namespace, then name
                status_icon = "✅" if op['phase'] == 'Succeeded' else "❌" if op['phase'] == 'Failed' else "⚠️"
                
                # Clean description: replace newlines and multiple spaces with single space
                description = op['description'] if op['description'] else 'No description'
                description = ' '.join(description.split())  # Normalizes all whitespace to single spaces
                description = description[:60] + '...' if len(description) > 60 else description
                
                operators_table.append([
                    op['display_name'] if op['display_name'] != 'Unknown' else op['name'],
                    op['namespace'],
                    op['version'],
                    f"{status_icon} {op['phase']}",
                    description
                ])
            
            if operators_table:
                print(tabulate(operators_table,
                             headers=['Operator', 'Namespace', 'Version', 'Status', 'Description'],
                             showindex=False, tablefmt="grid",
                             maxcolwidths=[35, 30, 15, 15, 50]))
            
        
        if self.operator_groups_data:
            print(f"\n👥 Operator Groups:")
            groups_table = []
            for group in self.operator_groups_data:
                target_ns = ', '.join(group['target_namespaces']) if group['target_namespaces'] else 'All Namespaces'
                groups_table.append([
                    group['name'],
                    group['namespace'],
                    target_ns,
                    group['upgrade_strategy']
                ])
            
            if groups_table:
                print(tabulate(groups_table,
                             headers=['Group Name', 'Namespace', 'Target Namespaces', 'Strategy'],
                             showindex=False, tablefmt="grid",
                             maxcolwidths=[25, 25, 30, 15]))


class MustGatherInfoProcessor(FileProcessor):
    """Processor for must-gather specific information files."""
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather specific files
        return (("etcd_info/" in filename and filename.endswith(".json")) or
                ("monitoring/alertmanager/status.json" in filename) or
                ("monitoring/prometheus/" in filename and filename.endswith(".json")) or
                ("monitoring/" in filename and filename.endswith(".json")))
    
    def process(self, content: str, filename: str) -> None:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Error parsing JSON content: {e}")
            return
        
        file_type = self._determine_file_type(filename)
        
        print(f"\n{'='*50}")
        print(f"MUST-GATHER INFO: {file_type}")
        print(f"{'='*50}")
        
        if "etcd_info" in filename:
            self._process_etcd_info(data, filename)
        elif "alertmanager/status" in filename:
            self._process_alertmanager_status(data)
        elif "prometheus" in filename:
            self._process_prometheus_info(data, filename)
        else:
            # Handle other monitoring files generically
            self._process_generic_monitoring_info(data, filename)
    
    def _determine_file_type(self, filename: str) -> str:
        """Determine the type of must-gather file."""
        if "etcd_info" in filename:
            if "member_list" in filename:
                return "ETCD Member List"
            elif "endpoint_health" in filename:
                return "ETCD Endpoint Health"
            elif "endpoint_status" in filename:
                return "ETCD Endpoint Status"
            elif "alarm_list" in filename:
                return "ETCD Alarm List"
        elif "alertmanager/status" in filename:
            return "AlertManager Status"
        elif "prometheus" in filename:
            if "tsdb.json" in filename:
                return "Prometheus TSDB Status"
            elif "config.json" in filename:
                return "Prometheus Configuration"
            elif "active-targets" in filename:
                return "Prometheus Active Targets"
            elif "alertmanagers.json" in filename:
                return "Prometheus AlertManagers"
            elif "flags.json" in filename:
                return "Prometheus Runtime Flags"
            elif "rules.json" in filename:
                return "Prometheus Rules"
            elif "runtimeinfo.json" in filename:
                return "Prometheus Runtime Info"
        
        return Path(filename).name
    
    def _process_etcd_info(self, data: dict, filename: str) -> None:
        """Process ETCD information."""
        if "member_list" in filename:
            print(f"\n🔧 ETCD Cluster Members:")
            if 'members' in data:
                member_table = []
                for member in data['members']:
                    member_table.append([
                        member.get('name', 'Unknown'),
                        member.get('ID', 'Unknown'),
                        ', '.join(member.get('clientURLs', [])),
                        ', '.join(member.get('peerURLs', []))
                    ])
                
                if member_table:
                    print(tabulate(member_table,
                                 headers=['Name', 'ID', 'Client URLs', 'Peer URLs'],
                                 showindex=False, tablefmt="grid"))
        
        elif "endpoint_health" in filename:
            print(f"\n💚 ETCD Endpoint Health:")
            # Data is a list of endpoint health objects
            if isinstance(data, list):
                for health_entry in data:
                    endpoint = health_entry.get('endpoint', 'Unknown')
                    health = health_entry.get('health', False)
                    took = health_entry.get('took', 'Unknown')
                    status = "✅ Healthy" if health else "❌ Unhealthy"
                    print(f"   {endpoint}: {status} (took: {took})")
                    if 'error' in health_entry:
                        print(f"     Error: {health_entry['error']}")
            else:
                # Fallback for older format
                for endpoint, health_info in data.items():
                    status = "✅ Healthy" if health_info.get('health') else "❌ Unhealthy"
                    print(f"   {endpoint}: {status}")
                    if 'error' in health_info:
                        print(f"     Error: {health_info['error']}")
        
        elif "endpoint_status" in filename:
            print(f"\n📊 ETCD Endpoint Status:")
            status_table = []
            # Data is a list of endpoint status objects
            if isinstance(data, list):
                for status_entry in data:
                    endpoint = status_entry.get('Endpoint', 'Unknown')
                    status_info = status_entry.get('Status', {})
                    status_table.append([
                        endpoint,
                        status_info.get('leader', 'Unknown'),
                        status_info.get('raftTerm', 'Unknown'),
                        status_info.get('raftIndex', 'Unknown'),
                        f"{status_info.get('dbSize', 0):,} bytes" if status_info.get('dbSize') else 'Unknown'
                    ])
            else:
                # Fallback for older format  
                for endpoint, status_info in data.items():
                    status_table.append([
                        endpoint,
                        status_info.get('Leader', 'Unknown'),
                        status_info.get('RaftTerm', 'Unknown'),
                        status_info.get('RaftIndex', 'Unknown'),
                        f"{status_info.get('DbSize', 0):,} bytes" if status_info.get('DbSize') else 'Unknown'
                    ])
            
            if status_table:
                print(tabulate(status_table,
                             headers=['Endpoint', 'Leader', 'Raft Term', 'Raft Index', 'DB Size'],
                             showindex=False, tablefmt="grid"))
    
    def _process_alertmanager_status(self, data: dict) -> None:
        """Process AlertManager status."""
        print(f"\n🚨 AlertManager Status:")
        
        # Extract version info
        version_info = data.get('versionInfo', {})
        version = version_info.get('version', 'Unknown')
        uptime = data.get('uptime', 'Unknown')
        
        # Extract cluster status
        cluster = data.get('cluster', {})
        cluster_status = cluster.get('status', 'Unknown')
        
        status_info = [
            ['Version', version],
            ['Cluster Status', f"✅ {cluster_status.title()}" if cluster_status == 'ready' else f"❌ {cluster_status.title()}"],
            ['Uptime', uptime]
        ]
        
        print(tabulate(status_info,
                     headers=['Property', 'Value'],
                     showindex=False, tablefmt="grid"))
        
        # Show cluster details if available
        if cluster:
            print(f"\n🔗 Cluster Details:")
            peers = cluster.get('peers', [])
            cluster_info = [
                ['Cluster Name', cluster.get('name', 'Unknown')],
                ['Peer Count', len(peers)],
                ['Status', cluster.get('status', 'Unknown')]
            ]
            
            print(tabulate(cluster_info,
                         headers=['Property', 'Value'],
                         showindex=False, tablefmt="grid"))
            
            # Show peer details if available
            if peers:
                print(f"\n👥 Cluster Peers:")
                peer_table = []
                for i, peer in enumerate(peers[:5], 1):  # Show max 5 peers
                    peer_table.append([
                        f"Peer {i}",
                        peer.get('address', 'Unknown'),
                        peer.get('name', 'Unknown')
                    ])
                
                print(tabulate(peer_table,
                             headers=['Peer', 'Address', 'Name'],
                             showindex=False, tablefmt="grid"))
        
        # Show build info if available  
        if version_info:
            print(f"\n🔧 Build Information:")
            build_info = [
                ['Build Date', version_info.get('buildDate', 'Unknown')],
                ['Go Version', version_info.get('goVersion', 'Unknown')],
                ['Branch', version_info.get('branch', 'Unknown')]
            ]
            print(tabulate(build_info,
                         headers=['Property', 'Value'],
                         showindex=False, tablefmt="grid"))
    
    def _process_prometheus_info(self, data: dict, filename: str) -> None:
        """Process Prometheus information."""
        if "tsdb.json" in filename:
            print(f"\n💾 Prometheus TSDB Status:")
            
            # Must-gather tsdb.json has data nested under 'data' key
            prometheus_data = data.get('data', data)  # Fallback to top-level if no 'data' key
            
            if 'labelValueCountByLabelName' in prometheus_data:
                label_counts = prometheus_data['labelValueCountByLabelName']
                # Show top label names by count (this is an array of objects)
                if isinstance(label_counts, list) and len(label_counts) > 0:
                    sorted_labels = sorted(label_counts, key=lambda x: x.get('value', 0), reverse=True)[:10]
                    
                    label_table = []
                    for item in sorted_labels:
                        label_name = item.get('name', 'Unknown')
                        count = item.get('value', 0)
                        label_table.append([label_name, f"{count:,}"])
                    
                    if label_table:
                        print(f"\n📋 Top Label Names by Value Count:")
                        print(tabulate(label_table,
                                     headers=['Label Name', 'Value Count'],
                                     showindex=False, tablefmt="grid"))
            
            # Show series count if available
            if 'seriesCountByMetricName' in prometheus_data:
                series_counts = prometheus_data['seriesCountByMetricName']
                if isinstance(series_counts, list) and len(series_counts) > 0:
                    total_series = sum(item.get('value', 0) for item in series_counts)
                    print(f"\n📈 Total Metrics Series: {total_series:,}")
                    
                    # Show top metrics by series count
                    sorted_metrics = sorted(series_counts, key=lambda x: x.get('value', 0), reverse=True)[:10]
                    metrics_table = []
                    for item in sorted_metrics:
                        metric_name = item.get('name', 'Unknown')[:50]  # Truncate long names
                        count = item.get('value', 0)
                        metrics_table.append([metric_name, f"{count:,}"])
                    
                    if metrics_table:
                        print(f"\n🏆 Top Metrics by Series Count:")
                        print(tabulate(metrics_table,
                                     headers=['Metric Name', 'Series Count'],
                                     showindex=False, tablefmt="grid"))
            
            # Show head stats if available
            if 'headStats' in prometheus_data:
                head_stats = prometheus_data['headStats']
                print(f"\n📊 TSDB Head Statistics:")
                stats_table = [
                    ['Total Series', f"{head_stats.get('numSeries', 0):,}"],
                    ['Label Pairs', f"{head_stats.get('numLabelPairs', 0):,}"],
                    ['Chunk Count', f"{head_stats.get('chunkCount', 0):,}"],
                ]
                print(tabulate(stats_table,
                             headers=['Metric', 'Value'],
                             showindex=False, tablefmt="grid"))
        
        elif "config.json" in filename:
            print(f"\n⚙️ Prometheus Configuration:")
            config_data = data.get('data', data)
            if isinstance(config_data, str):
                # Config is YAML string, show summary info
                print(f"   📄 Configuration size: {len(config_data):,} characters")
                
                # Extract some key info using basic string parsing
                job_count = config_data.count('job_name:')
                if job_count > 0:
                    print(f"   🎯 Configured scrape jobs: {job_count}")
                
                if 'remote_write:' in config_data:
                    print(f"   📡 Remote write: ✅ Enabled")
                else:
                    print(f"   📡 Remote write: ❌ Disabled")
            elif isinstance(config_data, dict):
                # Config is parsed YAML/JSON object
                print(f"   📄 Configuration sections: {len(config_data)} top-level")
                
                # Extract scrape_configs info
                scrape_configs = config_data.get('scrape_configs', [])
                if scrape_configs:
                    print(f"   🎯 Configured scrape jobs: {len(scrape_configs)}")
                    
                    # Show some job names
                    job_names = [config.get('job_name', 'Unknown') for config in scrape_configs[:5]]
                    print(f"   📝 Sample jobs: {', '.join(job_names)}")
                
                # Check for remote_write
                remote_write = config_data.get('remote_write', [])
                if remote_write:
                    print(f"   📡 Remote write: ✅ Enabled ({len(remote_write)} endpoints)")
                else:
                    print(f"   📡 Remote write: ❌ Disabled")
                
                # Check for global config
                global_config = config_data.get('global', {})
                if global_config:
                    scrape_interval = global_config.get('scrape_interval', 'Unknown')
                    evaluation_interval = global_config.get('evaluation_interval', 'Unknown')
                    print(f"   ⏱️ Scrape interval: {scrape_interval}")
                    print(f"   ⏱️ Evaluation interval: {evaluation_interval}")
            
        elif "flags.json" in filename:
            print(f"\n🏁 Prometheus Runtime Flags:")
            flags_data = data.get('data', {})
            if flags_data:
                # Show key configuration flags
                key_flags = [
                    ('Retention Time', flags_data.get('storage.tsdb.retention.time', 'Unknown')),
                    ('Retention Size', flags_data.get('storage.tsdb.retention.size', 'Unknown')),
                    ('Log Level', flags_data.get('log.level', 'Unknown')),
                    ('Query Timeout', flags_data.get('query.timeout', 'Unknown')),
                    ('Max Samples', f"{int(flags_data.get('query.max-samples', 0)):,}" if flags_data.get('query.max-samples', '0').isdigit() else flags_data.get('query.max-samples', 'Unknown')),
                    ('Web External URL', flags_data.get('web.external-url', 'Unknown')[:50] + '...' if len(flags_data.get('web.external-url', '')) > 50 else flags_data.get('web.external-url', 'Unknown'))
                ]
                
                flags_table = []
                for flag_name, flag_value in key_flags:
                    flags_table.append([flag_name, flag_value])
                
                print(tabulate(flags_table,
                             headers=['Flag', 'Value'],
                             showindex=False, tablefmt="grid"))
        
        elif "rules.json" in filename:
            print(f"\n📏 Prometheus Rules:")
            rules_data = data.get('data', {})
            if isinstance(rules_data, dict) and 'groups' in rules_data:
                groups = rules_data['groups']
                if groups:
                    total_rules = sum(len(group.get('rules', [])) for group in groups)
                    alerting_rules = sum(1 for group in groups for rule in group.get('rules', []) if rule.get('type') == 'alerting')
                    recording_rules = sum(1 for group in groups for rule in group.get('rules', []) if rule.get('type') == 'recording')
                    
                    print(f"   📊 Total rule groups: {len(groups)}")
                    print(f"   📊 Total rules: {total_rules}")
                    print(f"   🚨 Alerting rules: {alerting_rules}")
                    print(f"   📈 Recording rules: {recording_rules}")
                    
                    # Show top rule groups by rule count
                    if len(groups) > 0:
                        sorted_groups = sorted(groups, key=lambda x: len(x.get('rules', [])), reverse=True)[:5]
                        groups_table = []
                        for group in sorted_groups:
                            groups_table.append([
                                group.get('name', 'Unknown')[:40],
                                len(group.get('rules', [])),
                                f"{group.get('interval', 'Unknown')}"
                            ])
                        
                        if groups_table:
                            print(f"\n🏆 Top Rule Groups by Count:")
                            print(tabulate(groups_table,
                                         headers=['Group Name', 'Rules', 'Interval'],
                                         showindex=False, tablefmt="grid"))
            
        elif "runtimeinfo.json" in filename:
            print(f"\n🔧 Prometheus Runtime Info:")
            runtime_data = data.get('data', {})
            if runtime_data:
                # Show runtime information
                runtime_info = [
                    ('Start Time', runtime_data.get('startTime', 'Unknown')),
                    ('Storage Retention', runtime_data.get('storageRetention', 'Unknown')),
                    ('Chunk Count', f"{runtime_data.get('chunkCount', 0):,}"),
                    ('Time Series Count', f"{runtime_data.get('timeSeriesCount', 0):,}"),
                    ('Corrupted Chunks', f"{runtime_data.get('corruptedChunks', 0):,}"),
                ]
                
                runtime_table = []
                for info_name, info_value in runtime_info:
                    runtime_table.append([info_name, info_value])
                
                print(tabulate(runtime_table,
                             headers=['Property', 'Value'],
                             showindex=False, tablefmt="grid"))
        
        elif "alertmanagers.json" in filename:
            print(f"\n🚨 Prometheus AlertManagers:")
            alertmanagers_data = data.get('data', {})
            
            # Show active alertmanagers
            active_ams = alertmanagers_data.get('activeAlertmanagers', [])
            if active_ams:
                print(f"\n✅ Active AlertManagers ({len(active_ams)}):")
                active_table = []
                for am in active_ams:
                    url = am.get('url', 'Unknown')
                    active_table.append([url])
                
                if active_table:
                    print(tabulate(active_table,
                                 headers=['AlertManager URL'],
                                 showindex=False, tablefmt="grid"))
            
            # Show dropped alertmanagers
            dropped_ams = alertmanagers_data.get('droppedAlertmanagers', [])
            if dropped_ams:
                print(f"\n❌ Dropped AlertManagers ({len(dropped_ams)} total):")
                # Show only the last 5 dropped alertmanagers
                last_dropped = dropped_ams[-5:] if len(dropped_ams) > 5 else dropped_ams
                dropped_table = []
                for am in last_dropped:
                    url = am.get('url', 'Unknown')
                    dropped_table.append([url])
                
                if dropped_table:
                    print(f"   📋 Last {len(last_dropped)} dropped AlertManagers:")
                    print(tabulate(dropped_table,
                                 headers=['AlertManager URL'],
                                 showindex=False, tablefmt="grid"))
                    
                    if len(dropped_ams) > 5:
                        print(f"   ... and {len(dropped_ams) - 5} more dropped AlertManagers")
            
            if not active_ams and not dropped_ams:
                print("   No AlertManager information available.")
        
        elif "active-targets" in filename:
            print(f"\n🎯 Prometheus Active Targets:")
            targets_data = data.get('data', {})
            
            # Show active targets
            active_targets = targets_data.get('activeTargets', [])
            if active_targets:
                print(f"\n📊 Target Summary:")
                
                # Group targets by health status
                healthy_targets = [t for t in active_targets if t.get('health') == 'up']
                unhealthy_targets = [t for t in active_targets if t.get('health') != 'up']
                
                summary_table = [
                    ['Total Targets', f"{len(active_targets):,}"],
                    ['Healthy Targets', f"{len(healthy_targets):,}"],
                    ['Unhealthy Targets', f"{len(unhealthy_targets):,}"]
                ]
                
                print(tabulate(summary_table,
                             headers=['Metric', 'Count'],
                             showindex=False, tablefmt="grid"))
                
                # Group by job
                jobs = {}
                for target in active_targets:
                    labels = target.get('labels', {})
                    job = labels.get('job', 'Unknown')
                    if job not in jobs:
                        jobs[job] = {'total': 0, 'healthy': 0}
                    jobs[job]['total'] += 1
                    if target.get('health') == 'up':
                        jobs[job]['healthy'] += 1
                
                if jobs:
                    print(f"\n🎯 Targets by Job:")
                    jobs_table = []
                    for job, stats in sorted(jobs.items(), key=lambda x: x[1]['total'], reverse=True)[:10]:
                        health_pct = (stats['healthy'] / stats['total']) * 100 if stats['total'] > 0 else 0
                        status_icon = "✅" if health_pct == 100 else "⚠️" if health_pct >= 50 else "❌"
                        jobs_table.append([
                            job[:40],  # Truncate long job names
                            f"{stats['total']:,}",
                            f"{stats['healthy']:,}",
                            f"{status_icon} {health_pct:.1f}%"
                        ])
                    
                    if jobs_table:
                        print(tabulate(jobs_table,
                                     headers=['Job Name', 'Total', 'Healthy', 'Health %'],
                                     showindex=False, tablefmt="grid"))
                
                # Show unhealthy targets details if any
                if unhealthy_targets:
                    print(f"\n❌ Unhealthy Targets Details:")
                    unhealthy_table = []
                    for target in unhealthy_targets[:10]:  # Show first 10 unhealthy
                        labels = target.get('labels', {})
                        unhealthy_table.append([
                            labels.get('job', 'Unknown')[:30],
                            labels.get('instance', 'Unknown')[:30],
                            target.get('health', 'Unknown'),
                            target.get('lastError', 'Unknown')[:50]
                        ])
                    
                    if unhealthy_table:
                        print(tabulate(unhealthy_table,
                                     headers=['Job', 'Instance', 'Status', 'Last Error'],
                                     showindex=False, tablefmt="grid"))
                        
                        if len(unhealthy_targets) > 10:
                            print(f"   ... and {len(unhealthy_targets) - 10} more unhealthy targets")
            
            # Show dropped targets
            dropped_targets = targets_data.get('droppedTargets', [])
            if dropped_targets:
                print(f"\n🗑️ Dropped Targets ({len(dropped_targets)}):")
                print(f"   {len(dropped_targets)} targets were dropped from monitoring.")
            
            if not active_targets and not dropped_targets:
                print("   No target information available.")
    
    def _process_generic_monitoring_info(self, data: dict, filename: str) -> None:
        """Process generic monitoring files."""
        # Extract basic information from any JSON monitoring file
        if isinstance(data, dict):
            if 'status' in data and 'data' in data:
                # Standard Prometheus API response format
                status = data.get('status', 'Unknown')
                print(f"   📊 Status: {status}")
                
                data_content = data.get('data', {})
                if isinstance(data_content, dict):
                    print(f"   📋 Data keys: {len(data_content)} properties")
                elif isinstance(data_content, list):
                    print(f"   📋 Data items: {len(data_content)} entries")
                else:
                    print(f"   📋 Data type: {type(data_content).__name__}")
            else:
                # Generic JSON object
                print(f"   📋 Properties: {len(data)} top-level keys")
                
                # Show some basic statistics if it's a sizeable object
                if len(data) > 0:
                    key_sample = list(data.keys())[:5]
                    print(f"   🔑 Sample keys: {', '.join(key_sample)}")
        elif isinstance(data, list):
            print(f"   📋 Array with {len(data)} items")
        else:
            print(f"   📋 Data type: {type(data).__name__}")


class PersistentVolumeProcessor(FileProcessor):
    """Processor for persistent volume configuration files."""
    
    def __init__(self):
        self.volumes_data = []  # Store all persistent volumes for summary table
    
    def can_process(self, filename: str) -> bool:
        # Handle must-gather persistent volumes files
        return ("persistentvolumes" in filename and 
                filename.endswith('.json'))
    
    def process(self, content: str, filename: str) -> None:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Error parsing JSON content: {e}")
            return
        
        # Collect this volume's data for the summary table
        self._collect_volume_data(data, filename)
    
    def _collect_volume_data(self, data: dict, filename: str) -> None:
        """Collect persistent volume data for summary table."""
        # Extract metadata
        metadata = data.get('metadata', {})
        volume_name = metadata.get('name', 'Unknown')
        
        # Extract spec information
        spec = data.get('spec', {})
        capacity = spec.get('capacity', {})
        storage_capacity = capacity.get('storage', 'Unknown')
        access_modes = spec.get('accessModes', [])
        access_modes_str = ', '.join(access_modes) if access_modes else 'Unknown'
        storage_class_name = spec.get('storageClassName', 'Unknown')
        
        # Extract claimRef information
        claim_ref = spec.get('claimRef', {})
        claim_kind = claim_ref.get('kind', 'Unknown')
        claim_namespace = claim_ref.get('namespace', 'Unknown')
        claim_name = claim_ref.get('name', 'Unknown')
        
        # Extract status
        status = data.get('status', {})
        phase = status.get('phase', 'Unknown')
        
        # Store the volume data
        volume_info = {
            'name': volume_name,
            'storage_capacity': storage_capacity,
            'access_modes': access_modes_str,
            'claim_kind': claim_kind,
            'claim_namespace': claim_namespace,
            'claim_name': claim_name,
            'storage_class': storage_class_name,
            'phase': phase,
            'filename': filename
        }
        
        self.volumes_data.append(volume_info)
    
    def display_summary(self) -> None:
        """Display summary table of all persistent volumes."""
        if not self.volumes_data:
            return
        
        print(f"\n{'='*50}")
        print(f"💾 PERSISTENT VOLUMES ({len(self.volumes_data)} volumes)")
        print(f"{'='*50}")
        
        # Prepare table data
        table_data = []
        for volume in self.volumes_data:
            table_data.append([
                volume['name'],  # Full name, no truncation
                volume['storage_capacity'],
                volume['access_modes'],  # Full access modes
                volume['claim_kind'],  # Separate claim kind
                volume['claim_namespace'],  # Separate claim namespace
                volume['claim_name'],  # Separate claim name
                volume['storage_class'],  # Full storage class name
                volume['phase']
            ])
        
        # Sort by volume name for consistent display
        table_data.sort(key=lambda x: x[0])
        
        if table_data:
            print(tabulate(table_data,
                         headers=['Name', 'Capacity', 'Access Modes', 'Claim Kind', 'Claim Namespace', 'Claim Name', 'Storage Class', 'Phase'],
                         showindex=False, tablefmt="grid"))
            
            # Display summary statistics
            print(f"\n📊 Persistent Volume Summary:")
            
            # Count by phase
            phase_counts = {}
            storage_classes = {}
            total_storage = 0
            
            for volume in self.volumes_data:
                # Count phases
                phase = volume['phase']
                phase_counts[phase] = phase_counts.get(phase, 0) + 1
                
                # Count storage classes
                sc = volume['storage_class']
                storage_classes[sc] = storage_classes.get(sc, 0) + 1
                
                # Calculate total storage (basic approximation)
                try:
                    storage_str = volume['storage_capacity']
                    if storage_str.endswith('Gi'):
                        total_storage += int(storage_str[:-2])
                    elif storage_str.endswith('Ti'):
                        total_storage += int(storage_str[:-2]) * 1024
                    elif storage_str.endswith('Mi'):
                        total_storage += int(storage_str[:-2]) / 1024
                except:
                    pass  # Skip if can't parse storage
            
            # Display phase distribution
            if phase_counts:
                print(f"   Phase Distribution:")
                for phase, count in sorted(phase_counts.items()):
                    print(f"     • {phase}: {count} volumes")
            
            # Display storage class distribution
            if storage_classes:
                print(f"   Storage Class Distribution:")
                for sc, count in sorted(storage_classes.items()):
                    print(f"     • {sc}: {count} volumes")
            
            # Display approximate total storage
            if total_storage > 0:
                if total_storage >= 1024:
                    print(f"   Approximate Total Storage: {total_storage/1024:.1f} TiB")
                else:
                    print(f"   Approximate Total Storage: {total_storage:.1f} GiB")
        else:
            print("No persistent volume data available.")
    
    def get_volumes_data(self) -> List[Dict[str, Any]]:
        """Return collected persistent volumes data."""
        return self.volumes_data


class VolumeAttachmentProcessor(FileProcessor):
    """Processor for volume attachment files and API request counts."""
    
    def __init__(self):
        self.attachments_data = []  # Store individual volume attachments
        self.api_requests_data = None  # Store API request count data
        self.persistent_volumes_data = {}  # Store PV data keyed by PV name
    
    def can_process(self, filename: str) -> bool:
        # Handle volume attachment files, API request counts, and persistent volumes
        return (("cluster-scoped-resources/storage.k8s.io/volumeattachments/" in filename and filename.endswith('.yaml')) or
                ("apirequestcounts/volumeattachments.v1.storage.k8s.io.yaml" in filename) or
                ("cluster-scoped-resources/core/persistentvolumes/" in filename and filename.endswith('.yaml')))
    
    def process(self, content: str, filename: str) -> None:
        try:
            # Handle both JSON and YAML content
            if filename.endswith('.json'):
                data = json.loads(content)
            elif filename.endswith('.yaml') or filename.endswith('.yml'):
                data = yaml.safe_load(content)
            else:
                logger.error(f"Unsupported file format: {filename}")
                return
        except (json.JSONDecodeError, yaml.YAMLError) as e:
            logger.error(f"Error parsing file content for {filename}: {e}")
            return
        
        if "apirequestcounts/volumeattachments" in filename:
            self._process_api_request_counts(data, filename)
        elif "storage.k8s.io/volumeattachments/" in filename:
            self._process_volume_attachment(data, filename)
        elif "core/persistentvolumes/" in filename:
            self._process_persistent_volume(data, filename)
    
    def _process_api_request_counts(self, data: dict, filename: str) -> None:
        """Process volume attachment API request counts."""
        self.api_requests_data = data
        
        print(f"\n{'='*50}")
        print(f"VOLUME ATTACHMENT API REQUESTS")
        print(f"{'='*50}")
        
        status = data.get('status', {})
        current_hour = status.get('currentHour', {})
        last_24h = status.get('last24h', [])
        
        # Show current hour statistics
        if current_hour:
            total_requests = current_hour.get('requestCount', 0)
            by_node = current_hour.get('byNode', [])
            
            print(f"\n📊 Current Hour Activity:")
            print(f"   Total API Requests: {total_requests:,}")
            print(f"   Active Nodes: {len(by_node)}")
            
            if by_node:
                print(f"\n🖥️ Top Nodes by Request Count:")
                # Sort nodes by request count
                sorted_nodes = sorted(by_node, key=lambda x: x.get('requestCount', 0), reverse=True)[:10]
                
                nodes_table = []
                for node_data in sorted_nodes:
                    node_name = node_data.get('nodeName', 'Unknown')
                    request_count = node_data.get('requestCount', 0)
                    user_count = len(node_data.get('byUser', []))
                    nodes_table.append([node_name, f"{request_count:,}", user_count])
                
                if nodes_table:
                    print(tabulate(nodes_table,
                                 headers=['Node', 'Requests', 'Users'],
                                 showindex=False, tablefmt="grid",
                                 maxcolwidths=[30, 15, 10]))
                
                # Show top users across all nodes
                all_users = {}
                for node_data in by_node:
                    for user_data in node_data.get('byUser', []):
                        username = user_data.get('username', 'Unknown')
                        user_agent = user_data.get('userAgent', 'Unknown')
                        requests = user_data.get('requestCount', 0)
                        
                        key = f"{username} ({user_agent})"
                        all_users[key] = all_users.get(key, 0) + requests
                
                if all_users:
                    print(f"\n👤 Top Users by Request Count:")
                    sorted_users = sorted(all_users.items(), key=lambda x: x[1], reverse=True)[:10]
                    
                    users_table = []
                    for user_key, request_count in sorted_users:
                        users_table.append([user_key[:50], f"{request_count:,}"])
                    
                    print(tabulate(users_table,
                                 headers=['User (Agent)', 'Requests'],
                                 showindex=False, tablefmt="grid",
                                 maxcolwidths=[50, 15]))
        
        # Show 24h summary if available
        if last_24h:
            print(f"\n📅 Last 24 Hours Summary:")
            total_24h = sum(hour.get('requestCount', 0) for hour in last_24h)
            print(f"   Total Requests: {total_24h:,}")
            print(f"   Hours with Activity: {len([h for h in last_24h if h.get('requestCount', 0) > 0])}/24")
    
    def _process_volume_attachment(self, data: dict, filename: str) -> None:
        """Process individual volume attachment objects."""
        if not data or data.get('kind') != 'VolumeAttachment':
            return
        
        # Extract attachment information
        metadata = data.get('metadata', {})
        spec = data.get('spec', {})
        status = data.get('status', {})
        
        attachment_info = {
            'name': metadata.get('name', 'Unknown'),
            'attacher': spec.get('attacher', 'Unknown'),
            'node_name': spec.get('nodeName', 'Unknown'),
            'pv_name': spec.get('source', {}).get('persistentVolumeName', 'Unknown'),
            'attached': status.get('attached', False),
            'creation_timestamp': metadata.get('creationTimestamp', 'Unknown'),
            'filename': filename
        }
        
        self.attachments_data.append(attachment_info)
    
    def _process_persistent_volume(self, data: dict, filename: str) -> None:
        """Process persistent volume objects to get claim and storage class information."""
        if not data or data.get('kind') != 'PersistentVolume':
            return
        
        # Extract PV information
        metadata = data.get('metadata', {})
        spec = data.get('spec', {})
        claim_ref = spec.get('claimRef', {})
        
        pv_name = metadata.get('name', 'Unknown')
        
        pv_info = {
            'name': pv_name,
            'storage_class': spec.get('storageClassName', 'Unknown'),
            'claim_name': claim_ref.get('name', 'Unknown'),
            'claim_namespace': claim_ref.get('namespace', 'Unknown'),
            'capacity': spec.get('capacity', {}).get('storage', 'Unknown'),
            'access_modes': spec.get('accessModes', []),
            'phase': data.get('status', {}).get('phase', 'Unknown')
        }
        
        # Store PV data keyed by PV name for cross-referencing
        self.persistent_volumes_data[pv_name] = pv_info
    
    def display_summary(self) -> None:
        """Display summary of all volume attachment information."""
        if not self.attachments_data and not self.api_requests_data:
            return
        
        print(f"\n{'='*50}")
        print(f"🔗 VOLUME ATTACHMENTS SUMMARY")
        print(f"{'='*50}")
        
        if self.attachments_data:
            total_attachments = len(self.attachments_data)
            attached_count = len([a for a in self.attachments_data if a['attached']])
            unattached_count = total_attachments - attached_count
            
            print(f"\n📊 Volume Attachment Statistics:")
            stats_table = [
                ['Total Volume Attachments', f"{total_attachments:,}"],
                ['Successfully Attached', f"{attached_count:,}"],
                ['Unattached/Failed', f"{unattached_count:,}"]
            ]
            
            print(tabulate(stats_table,
                         headers=['Metric', 'Count'],
                         showindex=False, tablefmt="grid"))
            
            # Group by CSI driver/attacher
            attachers = {}
            nodes = {}
            for attachment in self.attachments_data:
                attacher = attachment['attacher']
                node = attachment['node_name']
                
                attachers[attacher] = attachers.get(attacher, 0) + 1
                nodes[node] = nodes.get(node, 0) + 1
            
            # Show CSI drivers
            if attachers:
                print(f"\n🔌 CSI Drivers/Attachers:")
                attacher_table = []
                for attacher, count in sorted(attachers.items(), key=lambda x: x[1], reverse=True):
                    attacher_table.append([attacher, f"{count:,}"])
                
                print(tabulate(attacher_table,
                             headers=['CSI Driver', 'Attachments'],
                             showindex=False, tablefmt="grid",
                             maxcolwidths=[40, 15]))
            
            # Show top nodes by attachment count
            if nodes:
                print(f"\n🖥️ Nodes by Attachment Count:")
                nodes_table = []
                for node, count in sorted(nodes.items(), key=lambda x: x[1], reverse=True)[:10]:
                    nodes_table.append([node, f"{count:,}"])
                
                print(tabulate(nodes_table,
                             headers=['Node', 'Attachments'],
                             showindex=False, tablefmt="grid",
                             maxcolwidths=[30, 15]))
            
            # Show detailed attachment list with enhanced PV information
            print(f"\n📋 Volume Attachments Details:")
            attachments_table = []
            for attachment in sorted(self.attachments_data, key=lambda x: x['node_name']):
                status_icon = "✅" if attachment['attached'] else "❌"
                
                # Cross-reference with PV data for enhanced information
                pv_name = attachment['pv_name']
                pv_info = self.persistent_volumes_data.get(pv_name, {})
                
                # Get enhanced information or fallback to defaults
                claim_name = pv_info.get('claim_name', 'Unknown')
                namespace = pv_info.get('claim_namespace', 'Unknown')
                storage_class = pv_info.get('storage_class', 'Unknown')
                
                attachments_table.append([
                    attachment['name'][:30],
                    attachment['node_name'],
                    namespace,
                    claim_name[:35],
                    storage_class[:25],
                    attachment['attacher'][:25],
                    f"{status_icon} {'Attached' if attachment['attached'] else 'Detached'}"
                ])
            
            if attachments_table:
                print(tabulate(attachments_table,
                             headers=['Attachment Name', 'Node', 'Namespace', 'Claim Name', 'Storage Class', 'CSI Driver', 'Status'],
                             showindex=False, tablefmt="grid",
                             maxcolwidths=[30, 20, 20, 35, 25, 25, 15]))
        
        if not self.attachments_data:
            print("No volume attachment data available.")


class ArchiveAnalyzer:
    """Main class for analyzing must-gather archive files."""
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.processors: List[FileProcessor] = [
            ClusterVersionProcessor(),  # Show cluster version first
            NetworkProcessor(),  # Show network configuration before nodes
            NodeProcessor(),
            MachineConfigPoolProcessor(),
            MetricsProcessor(),
            InfrastructureProcessor(),
            OLMOperatorsProcessor(),
            MustGatherInfoProcessor(),  # Process must-gather specific files
            PersistentVolumeProcessor(), # Add PersistentVolumeProcessor
            VolumeAttachmentProcessor() # Add VolumeAttachmentProcessor
        ]
        self.processed_files = 0
        self.skipped_files = 0
        self.filtered_files = 0  # Track pre-filtered files
        
        # Performance optimization settings
        self.enable_optimizations = self.config.get('enable_optimizations', True)
        self.performance_stats = {
            'start_time': 0,
            'filtering_time': 0,
            'processing_time': 0,
            'total_files': 0,
            'filtered_files': 0,
            'processed_files': 0
        }
    
    def _should_process_file(self, filename: str, archive_type: ArchiveType) -> bool:
        """Pre-filter files to skip obviously irrelevant ones."""
        if not self.enable_optimizations:
            return True
        
        # Skip directories
        if filename.endswith('/'):
            return False
        
        # For must-gather archives, apply aggressive filtering
        if archive_type == ArchiveType.MUST_GATHER:
            return self._should_process_mustgather_file(filename)
        
        # Default filtering
        return self._should_process_mustgather_file(filename)
    
    def _should_process_mustgather_file(self, filename: str) -> bool:
        """Optimized filtering for must-gather archives."""
        # Skip non-JSON files for most processors (except metrics which can be text)
        if not filename.endswith('.json') and not filename.endswith('/metrics'):
            # Allow YAML files for cluster version info, core nodes, OLM files, volume attachments, and persistent volumes
            if not (filename.endswith('.yaml') and ('clusterversion' in filename.lower() or 'core/nodes/' in filename or 'clusterserviceversions' in filename or 'olmconfigs' in filename or 'operatorgroups' in filename or 'volumeattachments' in filename or 'persistentvolumes' in filename or 'apirequestcounts' in filename)):
                return False
        
        # Target specific directories known to contain useful data
        target_paths = [
            'cluster-scoped-resources/config.openshift.io/clusterversions/',
            'cluster-scoped-resources/config.openshift.io/networks/',
            'cluster-scoped-resources/core/nodes/',
            'cluster-scoped-resources/core/persistentvolumes/',
            'cluster-scoped-resources/storage.k8s.io/volumeattachments/',
            'cluster-scoped-resources/apiserver.openshift.io/apirequestcounts/',
            'etcd_info/',
            'monitoring/',
            'namespaces/',
            # Skip most cluster-scoped-resources except config.openshift.io and core/nodes
            # Skip most detailed logs and debug info
        ]
        
        # Skip obviously irrelevant paths
        skip_patterns = [
            '/logs/',
            '_logs.log',
            '.log',
            'static-pods/',
            'host_service_logs/',
            'network_logs/',
            'pod_network_connectivity_check/',
            # Skip most API resource definitions
            'customresourcedefinitions/',
            'apiservices/',
            'validatingwebhookconfigurations/',
            'mutatingwebhookconfigurations/',
        ]
        
        # First, check if we should skip this file
        for skip_pattern in skip_patterns:
            if skip_pattern in filename:
                return False
        
        # Then check if it matches target paths
        for target_path in target_paths:
            if target_path in filename:
                return True
        
        # Special cases for important files
        if any(important in filename for important in [
            'version.json', 'network.json', 'infrastructure.json',
            'node.json', 'persistentvolume', 'machineconfigpool',
            'olm_operators.json', 'tsdb.json', 'member_list.json',
            'endpoint_health.json', 'status.json', 'clusterserviceversions',
            'olmconfigs', 'operatorgroups', 'volumeattachments', 'apirequestcounts'
        ]) or ('core/nodes/' in filename and filename.endswith('.yaml')):
            return True
        
        return False
    

    def analyze_file(self, file_path: str) -> None:
        """Analyze a must-gather archive file or directory."""
        # Start performance tracking
        self.performance_stats['start_time'] = time.time()
        
        # Check if it's a directory
        if Path(file_path).is_dir():
            archive_type = ArchiveType.MUST_GATHER
            detection_message = "Uncompressed must-gather directory detected"
        else:
            # Detect archive type for files
            archive_type, detection_message = detect_archive_type(file_path)
        
        welcome_text = f"Starting analysis of {file_path}"
        logger.info(welcome_text)
        print(welcome_text)
        
        type_info = f"🔍 Archive type detection: {detection_message}"
        logger.info(type_info)
        print(type_info)
        
        if archive_type == ArchiveType.UNKNOWN:
            raise ValueError(f"Unable to determine archive type: {detection_message}")
        
        if not Path(file_path).exists():
            raise FileNotFoundError(f"Path not found: {file_path}")
        
        # Show optimization status for large archives
        if self.enable_optimizations and archive_type == ArchiveType.MUST_GATHER:
            if Path(file_path).is_dir():
                opt_info = "⚡ Performance optimizations enabled for must-gather directory"
            else:
                opt_info = "⚡ Performance optimizations enabled for must-gather archive"
            logger.info(opt_info)
            print(opt_info)
        
        # Handle different archive types and directories
        if Path(file_path).is_dir():
            self._analyze_directory(file_path, archive_type)
        elif file_path.lower().endswith('.zip'):
            self._analyze_zip_archive(file_path, archive_type)
        else:
            self._analyze_tar_archive(file_path, archive_type)
        
        # Display node summary table if nodes were processed
        self._display_node_summary()
        
        # Display persistent volumes summary if volumes were processed
        self._display_persistent_volumes_summary()
        
        # Display volume attachments summary if volume attachments were processed
        self._display_volume_attachments_summary()
        
        # Display OLM operators summary if operators were processed
        self._display_olm_summary()
        
        self._print_summary()
    
    def _analyze_directory(self, dir_path: str, archive_type: ArchiveType) -> None:
        """Analyze a must-gather directory with optimizations."""
        import os
        
        # Walk through all files in the directory
        all_files = []
        for root, dirs, files in os.walk(dir_path):
            for file in files:
                file_path = os.path.join(root, file)
                # Convert to relative path from the must-gather root
                relative_path = os.path.relpath(file_path, dir_path)
                all_files.append((relative_path, file_path))
        
        total_files = len(all_files)
        logger.info(f"Found {total_files} files in directory")
        
        # Pre-filter files for performance if optimizations are enabled
        if self.enable_optimizations:
            candidate_files = [(rel_path, full_path) for rel_path, full_path in all_files 
                             if self._should_process_mustgather_file(rel_path)]
            self.filtered_files = total_files - len(candidate_files)
            logger.info(f"📊 Pre-filtering: {len(candidate_files)} candidates from {total_files:,} files ({len(candidate_files)/total_files*100:.1f}% efficiency)")
        else:
            candidate_files = all_files
            self.filtered_files = 0
        
        # Process files with appropriate processors
        processed_files = set()  # Track already processed files
        
        for processor in self.processors:
            for relative_path, full_path in candidate_files:
                if relative_path not in processed_files and processor.can_process(relative_path):
                    self._process_directory_file_with_processor(full_path, relative_path, processor)
                    processed_files.add(relative_path)
        
        self.performance_stats['processed_files'] = len(processed_files)
        self.performance_stats['total_files'] = total_files
        self.performance_stats['filtered_files'] = self.filtered_files
    
    def _process_directory_file_with_processor(self, full_path: str, relative_path: str, processor: FileProcessor) -> None:
        """Process a single file from a directory with the given processor."""
        try:
            with open(full_path, 'r', encoding='utf-8', errors='ignore') as file:
                content = file.read()
                processor.process(content, relative_path)
                self.processed_files += 1
        except Exception as e:
            logger.error(f"Error processing {relative_path}: {e}")
            self.skipped_files += 1

    def _analyze_tar_archive(self, file_path: str, archive_type: ArchiveType) -> None:
        """Analyze a tar.gz archive file with optimizations."""
        filter_start = time.time()
        
        with tarfile.open(file_path, "r:gz") as tar:
            total_members = len(tar.getmembers())
            self.performance_stats['total_files'] = total_members
            
            info_text = f"Found {total_members} files in tar.gz archive"
            logger.info(info_text)
            print(info_text)
            
            # Collect and filter files
            file_members = []
            filtered_count = 0
            
            for tarinfo in tar:
                if tarinfo.isfile():
                    if self._should_process_file(tarinfo.name, archive_type):
                        file_members.append(tarinfo)
                    else:
                        filtered_count += 1
            
            self.performance_stats['filtering_time'] = time.time() - filter_start
            self.performance_stats['filtered_files'] = filtered_count
            self.filtered_files = filtered_count
            
            # Show filtering results for large archives
            if self.enable_optimizations and archive_type == ArchiveType.MUST_GATHER:
                candidates = len(file_members)
                efficiency = (candidates / total_members) * 100 if total_members > 0 else 0
                filter_info = f"📊 Pre-filtering: {candidates:,} candidates from {total_members:,} files ({efficiency:.1f}% efficiency)"
                logger.info(filter_info)
                print(filter_info)
            
            # Process files in processor priority order
            process_start = time.time()
            processed_files = set()  # Track already processed files
            
            for processor in self.processors:
                for tarinfo in file_members:
                    if tarinfo.name not in processed_files and processor.can_process(tarinfo.name):
                        self._process_tar_member_with_processor(tar, tarinfo, processor)
                        processed_files.add(tarinfo.name)
            
            self.performance_stats['processing_time'] = time.time() - process_start
            self.performance_stats['processed_files'] = len(processed_files)
    
    def _analyze_zip_archive(self, file_path: str, archive_type: ArchiveType) -> None:
        """Analyze a zip archive file with optimizations."""
        filter_start = time.time()
        
        with zipfile.ZipFile(file_path, 'r') as zip_file:
            file_list = zip_file.namelist()
            total_files = len([f for f in file_list if not f.endswith('/')])
            self.performance_stats['total_files'] = total_files
            
            info_text = f"Found {total_files} files in zip archive"
            logger.info(info_text)
            print(info_text)
            
            # Filter files
            candidate_files = []
            filtered_count = 0
            
            for filename in file_list:
                if not filename.endswith('/'):
                    if self._should_process_file(filename, archive_type):
                        candidate_files.append(filename)
                    else:
                        filtered_count += 1
            
            self.performance_stats['filtering_time'] = time.time() - filter_start
            self.performance_stats['filtered_files'] = filtered_count
            self.filtered_files = filtered_count
            
            # Show filtering results for large archives
            if self.enable_optimizations and archive_type == ArchiveType.MUST_GATHER:
                candidates = len(candidate_files)
                efficiency = (candidates / total_files) * 100 if total_files > 0 else 0
                filter_info = f"📊 Pre-filtering: {candidates:,} candidates from {total_files:,} files ({efficiency:.1f}% efficiency)"
                logger.info(filter_info)
                print(filter_info)
            
            # Process files in processor priority order
            process_start = time.time()
            processed_files = set()  # Track already processed files
            
            for processor in self.processors:
                for filename in candidate_files:
                    if filename not in processed_files and processor.can_process(filename):
                        self._process_zip_member_with_processor(zip_file, filename, processor)
                        processed_files.add(filename)
            
            self.performance_stats['processing_time'] = time.time() - process_start
            self.performance_stats['processed_files'] = len(processed_files)
    
    def _process_zip_member_with_processor(self, zip_file: zipfile.ZipFile, filename: str, processor: FileProcessor) -> None:
        """Process a single member of the zip file with a specific processor."""
        try:
            with zip_file.open(filename) as file:
                content = file.read().decode('utf-8', errors='ignore')
            
            processor.process(content, filename)
            self.processed_files += 1
        except Exception as e:
            logger.error(f"Error processing {filename}: {e}")
            self.skipped_files += 1
    
    def _process_tar_member_with_processor(self, tar: tarfile.TarFile, tarinfo: tarfile.TarInfo, processor: FileProcessor) -> None:
        """Process a single member of the tar file with a specific processor."""
        try:
            content = self._extract_file_content(tar, tarinfo)
            processor.process(content, tarinfo.name)
            self.processed_files += 1
        except Exception as e:
            logger.error(f"Error processing {tarinfo.name}: {e}")
            self.skipped_files += 1
    
    def _extract_file_content(self, tar: tarfile.TarFile, tarinfo: tarfile.TarInfo) -> str:
        """Extract content from a tar member."""
        target_member = tar.getmember(tarinfo.name)
        extracted_file = tar.extractfile(target_member)
        if extracted_file is None:
            raise ValueError(f"Could not extract file: {tarinfo.name}")
        return extracted_file.read().decode('utf-8', errors='ignore')
    
    def _display_node_summary(self) -> None:
        """Display a summary table of all processed nodes."""
        # Find the NodeProcessor and get its data
        node_processor = None
        for processor in self.processors:
            if isinstance(processor, NodeProcessor):
                node_processor = processor
                break
        
        if not node_processor or not node_processor.node_data:
            return  # No node data to display
        
        # Prepare the summary table data
        summary_table = []
        for node in node_processor.node_data:
            summary_table.append([
                node['node_name'][:25],  # Truncate long names
                f"{node['cpu_allocatable']:.2f}",
                f"{node['memory_allocatable']:.1f} GB",
                node['instance_type'][:15] if node['instance_type'] != 'Unknown' else 'Unknown',
                node['os_id'],
                node['os_version'][:20],  # Truncate long versions
                node['kernel_version'][:25],  # Truncate long kernel versions
                node['host_ip'],
                f"{node['resource_allocation_pct']:.1f}%"
            ])
        
        # Sort by node name for consistent display
        summary_table.sort(key=lambda x: x[0])
        
        summary_text = f"""

{'='*50}
📊 NODES SUMMARY TABLE
{'='*50}

{tabulate(summary_table, 
         headers=['Node Name', 'CPU Alloc', 'Memory Alloc', 'Instance Type', 'OS ID', 'OS Version', 'Kernel Version', 'Host IP', '% CPU Reserved'], 
         showindex=False, tablefmt="grid")}

💡 Total Nodes: {len(summary_table)}
"""
        print(summary_text)

    def _display_persistent_volumes_summary(self) -> None:
        """Display a summary table of all processed persistent volumes."""
        # Find the PersistentVolumeProcessor and get its data
        pv_processor = None
        for processor in self.processors:
            if isinstance(processor, PersistentVolumeProcessor):
                pv_processor = processor
                break
        
        if not pv_processor or not pv_processor.volumes_data:
            return  # No persistent volume data to display
        
        pv_processor.display_summary()
    
    def _display_volume_attachments_summary(self) -> None:
        """Display a summary table of all processed volume attachments."""
        # Find the VolumeAttachmentProcessor and get its data
        va_processor = None
        for processor in self.processors:
            if isinstance(processor, VolumeAttachmentProcessor):
                va_processor = processor
                break
        
        if not va_processor or (not va_processor.attachments_data and not va_processor.api_requests_data):
            return  # No volume attachment data to display
        
        va_processor.display_summary()

    def _display_olm_summary(self) -> None:
        """Display a summary table of all processed OLM operators."""
        # Find the OLMOperatorsProcessor and get its data
        olm_processor = None
        for processor in self.processors:
            if isinstance(processor, OLMOperatorsProcessor):
                olm_processor = processor
                break
        
        if not olm_processor:
            return  # No OLM processor found
        
        olm_processor.display_summary()

    def _print_summary(self) -> None:
        """Print analysis summary with performance stats."""
        total_time = time.time() - self.performance_stats['start_time']
        
        summary = f"""
{'='*50}
ANALYSIS SUMMARY
{'='*50}
Files processed: {self.processed_files}
Files skipped: {self.skipped_files}
Total files: {self.processed_files + self.skipped_files}"""
        
        # Add performance stats for optimized runs
        if self.enable_optimizations and self.performance_stats['total_files'] > 0:
            summary += f"""
Files pre-filtered: {self.filtered_files:,}
Total files in archive: {self.performance_stats['total_files']:,}
Processing efficiency: {(self.processed_files / self.performance_stats['total_files']) * 100:.2f}%
Total analysis time: {total_time:.2f}s"""
            
            if self.performance_stats['filtering_time'] > 0:
                summary += f"""
Filtering time: {self.performance_stats['filtering_time']:.2f}s
Processing time: {self.performance_stats['processing_time']:.2f}s"""
        
        print(summary)


# No longer needed - mixin is now inherited through FileProcessor base class


class MustGatherComparator:
    """Class for comparing two must-gather archive files or directories."""
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.analyzer_a = ArchiveAnalyzer(config)
        self.analyzer_b = ArchiveAnalyzer(config)
        self.terminal_width = 160  # Default terminal width for side-by-side tables
        
    def _get_table_width(self, data: List[List], headers: List[str]) -> int:
        """Calculate the width of a table when rendered."""
        if not data:
            return 0
        
        # Calculate column widths
        col_widths = [len(str(h)) for h in headers]
        for row in data:
            for i, cell in enumerate(row):
                if i < len(col_widths):
                    col_widths[i] = max(col_widths[i], len(str(cell)))
        
        # Grid format adds: | <content> | for each column, plus borders
        # Each column takes: width + 2 (spaces) + 1 (left border), plus final right border
        total_width = sum(col_widths) + len(col_widths) * 3 + 1
        return total_width
    
    def _print_tables_side_by_side(self, table1_data: List[List], table1_headers: List[str],
                                   table2_data: List[List], table2_headers: List[str],
                                   title1: str = "", title2: str = "", spacing: int = 3) -> None:
        """Print two tables side-by-side with proper alignment."""
        # Generate table strings
        table1_str = tabulate(table1_data, headers=table1_headers, showindex=False, tablefmt="grid")
        table2_str = tabulate(table2_data, headers=table2_headers, showindex=False, tablefmt="grid")
        
        # Split into lines
        table1_lines = table1_str.split('\n')
        table2_lines = table2_str.split('\n')
        
        # Get widths
        table1_width = max(len(line) for line in table1_lines) if table1_lines else 0
        table2_width = max(len(line) for line in table2_lines) if table2_lines else 0
        
        # Print titles if provided
        if title1 or title2:
            title1_padded = title1.ljust(table1_width)
            title2_padded = title2.ljust(table2_width)
            print(f"{title1_padded}{' ' * spacing}{title2_padded}")
        
        # Pad tables to same number of lines
        max_lines = max(len(table1_lines), len(table2_lines))
        while len(table1_lines) < max_lines:
            table1_lines.append(' ' * table1_width)
        while len(table2_lines) < max_lines:
            table2_lines.append(' ' * table2_width)
        
        # Print side by side
        for line1, line2 in zip(table1_lines, table2_lines):
            # Pad first table line to consistent width
            line1_padded = line1.ljust(table1_width)
            print(f"{line1_padded}{' ' * spacing}{line2}")
    
    def _can_print_side_by_side(self, width1: int, width2: int, spacing: int = 3) -> bool:
        """Check if two tables can fit side-by-side in the terminal."""
        return (width1 + width2 + spacing) <= self.terminal_width
        
    def compare_sources(self, source_a: str, source_b: str) -> None:
        """Compare two must-gather sources (archives or directories)."""
        import os
        from pathlib import Path
        
        # Get short names for display - handle both files and directories
        if Path(source_a).is_dir():
            name_a = Path(source_a).name[:30]
            type_a = "(directory)"
        else:
            name_a = Path(source_a).stem.replace('.tar', '')[:30]
            type_a = "(archive)"
            
        if Path(source_b).is_dir():
            name_b = Path(source_b).name[:30]
            type_b = "(directory)"
        else:
            name_b = Path(source_b).stem.replace('.tar', '')[:30]
            type_b = "(archive)"
        
        print(f"{'='*80}")
        print(f"🔍 MUST-GATHER COMPARISON")
        print(f"{'='*80}")
        print(f"📄 Source A: {name_a} {type_a}")
        print(f"📄 Source B: {name_b} {type_b}")
        print(f"{'='*80}")
        
        # Analyze both sources
        print(f"\n🔄 Analyzing Source A...")
        self.analyzer_a.analyze_file(source_a)
        
        print(f"\n🔄 Analyzing Source B...")  
        self.analyzer_b.analyze_file(source_b)
        
        # Now perform comparisons for each processor type
        print(f"\n{'='*80}")
        print(f"📊 COMPARISON RESULTS")
        print(f"{'='*80}")
        
        self._compare_cluster_versions(name_a, name_b)
        self._compare_networks(name_a, name_b)
        self._compare_nodes(name_a, name_b)
        self._compare_infrastructure(name_a, name_b)
        self._compare_olm_operators(name_a, name_b)
        self._compare_volume_attachments(name_a, name_b)
        self._compare_etcd_info(name_a, name_b)
        
    def _get_processor_data(self, analyzer: 'ArchiveAnalyzer', processor_type: type):
        """Get data from a specific processor type in the analyzer."""
        for processor in analyzer.processors:
            if isinstance(processor, processor_type):
                return processor
        return None
    
    def _compare_cluster_versions(self, name_a: str, name_b: str) -> None:
        """Compare cluster version information."""
        print(f"\n{'='*50}")
        print(f"🎯 CLUSTER VERSION COMPARISON") 
        print(f"{'='*50}")
        
        cv_a = self._get_processor_data(self.analyzer_a, ClusterVersionProcessor)
        cv_b = self._get_processor_data(self.analyzer_b, ClusterVersionProcessor)
        
        # Try to display side-by-side if both have data
        if cv_a and cv_a.cluster_data and cv_b and cv_b.cluster_data:
            table_a, headers = self._build_cluster_version_table(cv_a.cluster_data)
            table_b, _ = self._build_cluster_version_table(cv_b.cluster_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}):"
                title_b = f"📄 Source B ({name_b}):"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                return
        
        # Fall back to vertical display
        if cv_a and cv_a.cluster_data:
            print(f"\n📄 Source A ({name_a}):")
            cv_a.display_summary()
        else:
            print(f"\n📄 Source A ({name_a}): No cluster version data")
            
        if cv_b and cv_b.cluster_data:
            print(f"\n📄 Source B ({name_b}):")
            cv_b.display_summary()  
        else:
            print(f"\n📄 Source B ({name_b}): No cluster version data")
    
    def _compare_nodes(self, name_a: str, name_b: str) -> None:
        """Compare node information."""
        print(f"\n{'='*50}")
        print(f"🖥️ NODES COMPARISON")
        print(f"{'='*50}")
        
        node_a = self._get_processor_data(self.analyzer_a, NodeProcessor)
        node_b = self._get_processor_data(self.analyzer_b, NodeProcessor)
        
        # Check if both have data and can be printed side-by-side
        if node_a and node_a.node_data and node_b and node_b.node_data:
            table_a, headers = self._build_compact_nodes_table(node_a.node_data)
            table_b, _ = self._build_compact_nodes_table(node_b.node_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}) - {len(node_a.node_data)} nodes:"
                title_b = f"📄 Source B ({name_b}) - {len(node_b.node_data)} nodes:"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                return
        
        # Fall back to vertical printing
        if node_a and node_a.node_data:
            print(f"\n📄 Source A ({name_a}) - {len(node_a.node_data)} nodes:")
            self._display_compact_nodes(node_a.node_data)
        else:
            print(f"\n📄 Source A ({name_a}): No node data")
            
        if node_b and node_b.node_data:
            print(f"\n📄 Source B ({name_b}) - {len(node_b.node_data)} nodes:")
            self._display_compact_nodes(node_b.node_data)
        else:
            print(f"\n📄 Source B ({name_b}): No node data")
    
    def _compare_olm_operators(self, name_a: str, name_b: str) -> None:
        """Compare OLM operators information."""
        print(f"\n{'='*50}")
        print(f"📦 OLM OPERATORS COMPARISON")
        print(f"{'='*50}")
        
        olm_a = self._get_processor_data(self.analyzer_a, OLMOperatorsProcessor)
        olm_b = self._get_processor_data(self.analyzer_b, OLMOperatorsProcessor)
        
        # Check if both have data and can be printed side-by-side
        if olm_a and olm_a.csv_data and olm_b and olm_b.csv_data:
            table_a, headers = self._build_compact_operators_table(olm_a.csv_data)
            table_b, _ = self._build_compact_operators_table(olm_b.csv_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}) - {len(olm_a.csv_data)} operators:"
                title_b = f"📄 Source B ({name_b}) - {len(olm_b.csv_data)} operators:"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                
                # Show "more" indicator if needed
                if len(olm_a.csv_data) > 10 or len(olm_b.csv_data) > 10:
                    more_a = f"... and {len(olm_a.csv_data) - 10} more" if len(olm_a.csv_data) > 10 else ""
                    more_b = f"... and {len(olm_b.csv_data) - 10} more" if len(olm_b.csv_data) > 10 else ""
                    # Approximate width for alignment
                    more_a_padded = more_a.ljust(width_a)
                    print(f"{more_a_padded}   {more_b}")
                return
        
        # Fall back to vertical printing
        if olm_a and olm_a.csv_data:
            print(f"\n📄 Source A ({name_a}) - {len(olm_a.csv_data)} operators:")
            self._display_compact_operators(olm_a.csv_data)
        else:
            print(f"\n📄 Source A ({name_a}): No OLM operators data")
            
        if olm_b and olm_b.csv_data:
            print(f"\n📄 Source B ({name_b}) - {len(olm_b.csv_data)} operators:")
            self._display_compact_operators(olm_b.csv_data)
        else:
            print(f"\n📄 Source B ({name_b}): No OLM operators data")

    def _compare_networks(self, name_a: str, name_b: str) -> None:
        """Compare network information."""
        print(f"\n{'='*50}")
        print(f"🌐 NETWORK COMPARISON")
        print(f"{'='*50}")
        
        net_a = self._get_processor_data(self.analyzer_a, NetworkProcessor)
        net_b = self._get_processor_data(self.analyzer_b, NetworkProcessor)
        
        # Try to display side-by-side if both have data
        if net_a and net_a.network_data and net_b and net_b.network_data:
            table_a, headers = self._build_network_table(net_a.network_data)
            table_b, _ = self._build_network_table(net_b.network_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}):"
                title_b = f"📄 Source B ({name_b}):"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                return
        
        # Fall back to vertical display
        if net_a and net_a.network_data:
            print(f"\n📄 Source A ({name_a}):")
            net_a.display_summary()
        else:
            print(f"\n📄 Source A ({name_a}): No network data")
            
        if net_b and net_b.network_data:
            print(f"\n📄 Source B ({name_b}):")
            net_b.display_summary()
        else:
            print(f"\n📄 Source B ({name_b}): No network data")

    def _compare_infrastructure(self, name_a: str, name_b: str) -> None:
        """Compare infrastructure information."""
        print(f"\n{'='*50}")
        print(f"🏗️ INFRASTRUCTURE COMPARISON")
        print(f"{'='*50}")
        
        infra_a = self._get_processor_data(self.analyzer_a, InfrastructureProcessor)
        infra_b = self._get_processor_data(self.analyzer_b, InfrastructureProcessor)
        
        # Try to display side-by-side if both have data
        if infra_a and infra_a.infrastructure_data and infra_b and infra_b.infrastructure_data:
            table_a, headers = self._build_infrastructure_table(infra_a.infrastructure_data)
            table_b, _ = self._build_infrastructure_table(infra_b.infrastructure_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}):"
                title_b = f"📄 Source B ({name_b}):"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                return
        
        # Fall back to vertical display
        if infra_a and infra_a.infrastructure_data:
            print(f"\n📄 Source A ({name_a}):")
            infra_a.display_summary()
        else:
            print(f"\n📄 Source A ({name_a}): No infrastructure data")
            
        if infra_b and infra_b.infrastructure_data:
            print(f"\n📄 Source B ({name_b}):")
            infra_b.display_summary()
        else:
            print(f"\n📄 Source B ({name_b}): No infrastructure data")

    def _compare_volume_attachments(self, name_a: str, name_b: str) -> None:
        """Compare volume attachments information."""
        print(f"\n{'='*50}")
        print(f"💾 VOLUME ATTACHMENTS COMPARISON")
        print(f"{'='*50}")
        
        vol_a = self._get_processor_data(self.analyzer_a, VolumeAttachmentProcessor)
        vol_b = self._get_processor_data(self.analyzer_b, VolumeAttachmentProcessor)
        
        # Check if both have data and can be printed side-by-side
        if vol_a and vol_a.attachments_data and vol_b and vol_b.attachments_data:
            table_a, headers = self._build_compact_volume_attachments_table(vol_a.attachments_data, vol_a.persistent_volumes_data)
            table_b, _ = self._build_compact_volume_attachments_table(vol_b.attachments_data, vol_b.persistent_volumes_data)
            
            width_a = self._get_table_width(table_a, headers)
            width_b = self._get_table_width(table_b, headers)
            
            if self._can_print_side_by_side(width_a, width_b):
                print()
                title_a = f"📄 Source A ({name_a}) - {len(vol_a.attachments_data)} attachments:"
                title_b = f"📄 Source B ({name_b}) - {len(vol_b.attachments_data)} attachments:"
                self._print_tables_side_by_side(table_a, headers, table_b, headers, title_a, title_b)
                
                # Show "more" indicator if needed
                if len(vol_a.attachments_data) > 10 or len(vol_b.attachments_data) > 10:
                    more_a = f"... and {len(vol_a.attachments_data) - 10} more" if len(vol_a.attachments_data) > 10 else ""
                    more_b = f"... and {len(vol_b.attachments_data) - 10} more" if len(vol_b.attachments_data) > 10 else ""
                    # Approximate width for alignment
                    more_a_padded = more_a.ljust(width_a)
                    print(f"{more_a_padded}   {more_b}")
                return
        
        # Fall back to vertical printing
        if vol_a and vol_a.attachments_data:
            print(f"\n📄 Source A ({name_a}) - {len(vol_a.attachments_data)} attachments:")
            self._display_compact_volume_attachments(vol_a.attachments_data, vol_a.persistent_volumes_data)
        else:
            print(f"\n📄 Source A ({name_a}): No volume attachments data")
            
        if vol_b and vol_b.attachments_data:
            print(f"\n📄 Source B ({name_b}) - {len(vol_b.attachments_data)} attachments:")
            self._display_compact_volume_attachments(vol_b.attachments_data, vol_b.persistent_volumes_data)
        else:
            print(f"\n📄 Source B ({name_b}): No volume attachments data")

    def _compare_etcd_info(self, name_a: str, name_b: str) -> None:
        """Compare ETCD information."""
        print(f"\n{'='*50}")
        print(f"🔧 ETCD COMPARISON")
        print(f"{'='*50}")
        
        print(f"\n📄 Source A ({name_a}): ETCD information processed during analysis")
        print(f"\n📄 Source B ({name_b}): ETCD information processed during analysis")
        print(f"\n💡 Detailed ETCD information can be found in the analysis sections above.")

    def _build_cluster_version_table(self, data: Dict) -> Tuple[List[List], List[str]]:
        """Build cluster version table data and headers."""
        cluster_id = data.get('spec', {}).get('clusterID', 'Unknown')
        desired_version = data.get('spec', {}).get('desiredUpdate', {}).get('version')
        if not desired_version:
            desired_version = data.get('status', {}).get('desired', {}).get('version', 'Unknown')
        
        table_data = [
            ['Cluster ID', cluster_id[:36] if len(cluster_id) > 36 else cluster_id],  # Truncate long IDs
            ['Desired Version', desired_version]
        ]
        
        # Add version history if available
        history = data.get('status', {}).get('history', [])
        if history and desired_version != 'Unknown':
            # Look for the history entry matching the desired version
            matching_history = None
            for entry in history:
                if entry.get('version') == desired_version:
                    matching_history = entry
                    break
            
            if matching_history:
                started_time = matching_history.get('startedTime', 'Unknown')
                completion_time = matching_history.get('completionTime', 'Not completed')
                
                # Format timestamps if they exist (compact format)
                if started_time != 'Unknown':
                    try:
                        from datetime import datetime
                        started_dt = datetime.fromisoformat(started_time.replace('Z', '+00:00'))
                        started_time = started_dt.strftime('%Y-%m-%d %H:%M')
                    except:
                        pass
                
                if completion_time != 'Not completed':
                    try:
                        from datetime import datetime
                        completion_dt = datetime.fromisoformat(completion_time.replace('Z', '+00:00'))
                        completion_time = completion_dt.strftime('%Y-%m-%d %H:%M')
                    except:
                        pass
                
                # Add history data to table
                table_data.append(['Started Time', started_time])
                table_data.append(['Completion Time', completion_time])
                table_data.append(['State', matching_history.get('state', 'Unknown')])
                table_data.append(['Verified', str(matching_history.get('verified', 'Unknown'))])
        
        headers = ['Property', 'Value']
        return table_data, headers
    
    def _build_network_table(self, data: Dict) -> Tuple[List[List], List[str]]:
        """Build network table data and headers."""
        status = data.get('status', {})
        table_data = []
        
        # Cluster Network
        cluster_network = status.get('clusterNetwork', [])
        if cluster_network and len(cluster_network) > 0:
            network = cluster_network[0]
            if isinstance(network, dict):
                cidr = network.get('cidr', 'Unknown')
                host_prefix = network.get('hostPrefix', 'Unknown')
                table_data.append(['Cluster CIDR', cidr])
                table_data.append(['Host Prefix', f"/{host_prefix}" if host_prefix != 'Unknown' else 'Unknown'])
        
        # Service Network
        service_network = status.get('serviceNetwork', [])
        if service_network and len(service_network) > 0:
            table_data.append(['Service Network', service_network[0]])
        
        # Network Type
        network_type = status.get('networkType', 'Unknown')
        table_data.append(['Network Type', network_type])
        
        headers = ['Property', 'Value']
        return table_data, headers
    
    def _build_infrastructure_table(self, data: Dict) -> Tuple[List[List], List[str]]:
        """Build infrastructure table data and headers."""
        table_data = []
        
        if 'status' in data:
            status = data['status']
            table_data = [
                ["Infrastructure Name", status.get('infrastructureName', 'N/A')],
                ["Platform", status.get('platform', 'N/A')],
                ["API Server URL", status.get('apiServerURL', 'N/A')[:40] + "..." if len(status.get('apiServerURL', 'N/A')) > 43 else status.get('apiServerURL', 'N/A')],
                ["Control Plane Topology", status.get('controlPlaneTopology', 'N/A')],
                ["Infrastructure Topology", status.get('infrastructureTopology', 'N/A')],
                ["Platform Status", status.get('platformStatus', {}).get('type', 'N/A')]
            ]
        
        headers = ['Property', 'Value']
        return table_data, headers
    
    def _build_compact_nodes_table(self, node_data: List[Dict]) -> Tuple[List[List], List[str]]:
        """Build compact node table data and headers."""
        if not node_data:
            return [], []
            
        sorted_nodes = sorted(node_data, key=lambda x: x.get('node_name', 'Unknown'))
        summary_table = []
        
        for node in sorted_nodes:
            node_name = node.get('node_name', 'Unknown')
            ip = node.get('host_ip', 'Unknown')
            
            ready_icon = "✅" if node.get('ready', 'Unknown') == 'True' else "❌"
            cpu_capacity = node.get('cpu_capacity', 0)
            cpu_short = f"{cpu_capacity:.0f}c" if cpu_capacity else "0c"
            
            memory_capacity = node.get('memory_capacity', 0)
            mem_short = f"{memory_capacity:.0f}G" if memory_capacity else "0G"
            
            summary_table.append([
                node_name,
                ip, 
                ready_icon,
                cpu_short,
                mem_short
            ])
        
        headers = ['Node', 'IP', 'Rdy', 'CPU', 'Mem']
        return summary_table, headers
    
    def _build_compact_operators_table(self, csv_data: List[Dict]) -> Tuple[List[List], List[str]]:
        """Build compact operators table data and headers."""
        if not csv_data:
            return [], []
            
        operator_table = []
        for operator in sorted(csv_data, key=lambda x: (x['namespace'], x['name']))[:10]:  # Limit to 10 for comparison
            status_icon = "✅" if operator['phase'] == 'Succeeded' else "❌"
            
            op_name = operator['name']
            if 'OpenShift' in op_name:
                op_name = op_name.replace('OpenShift ', 'OCP ')
            if 'Red Hat' in op_name:
                op_name = op_name.replace('Red Hat ', 'RH ')
            op_name = op_name.replace('Operator', 'Op').replace('operator', 'op')
            
            ns_short = operator['namespace'].replace('openshift-', '').replace('operator-', '')[:15]
            
            operator_table.append([
                op_name[:20],
                ns_short,
                status_icon
            ])
        
        headers = ['Operator', 'Namespace', 'St']
        return operator_table, headers
    
    def _build_compact_volume_attachments_table(self, attachments_data: List[Dict], pv_data: Dict) -> Tuple[List[List], List[str]]:
        """Build compact volume attachments table data and headers."""
        if not attachments_data:
            return [], []
            
        attachment_table = []
        for attachment in attachments_data[:10]:  # Limit to 10 for comparison
            # Get claim name from PV data
            pv_name = attachment.get('pv_name', 'Unknown')
            pv_info = pv_data.get(pv_name, {})
            claim_name = pv_info.get('claim_name', 'Unknown')
            claim_short = claim_name[:25] + "..." if len(claim_name) > 28 else claim_name
            
            node_name = attachment.get('node_name', 'Unknown')
            node_short = node_name.replace('srvmocp', '').replace('mgmt', '')[:10]
            
            status_icon = "✅" if attachment.get('attached', False) else "❌"
            
            attachment_table.append([
                claim_short,
                node_short,
                status_icon
            ])
        
        headers = ['Claim Name', 'Node', 'Status']
        return attachment_table, headers

    def _display_compact_nodes(self, node_data: List[Dict]) -> None:
        """Display nodes in compact format for comparison."""
        if not node_data:
            return
            
        sorted_nodes = sorted(node_data, key=lambda x: x.get('node_name', 'Unknown'))
        summary_table = []
        
        for node in sorted_nodes:
            node_name = node.get('node_name', 'Unknown')
            ip = node.get('host_ip', 'Unknown')
            
            ready_icon = "✅" if node.get('ready', 'Unknown') == 'True' else "❌"
            cpu_capacity = node.get('cpu_capacity', 0)
            cpu_short = f"{cpu_capacity:.0f}c" if cpu_capacity else "0c"
            
            memory_capacity = node.get('memory_capacity', 0)
            mem_short = f"{memory_capacity:.0f}G" if memory_capacity else "0G"
            
            summary_table.append([
                node_name,
                ip, 
                ready_icon,
                cpu_short,
                mem_short
            ])
        
        print(tabulate(summary_table,
                     headers=['Node', 'IP', 'Rdy', 'CPU', 'Mem'],
                     showindex=False, tablefmt="grid"))
    
    def _display_compact_operators(self, csv_data: List[Dict]) -> None:
        """Display operators in compact format for comparison."""
        if not csv_data:
            return
            
        operator_table = []
        for operator in sorted(csv_data, key=lambda x: (x['namespace'], x['name']))[:10]:  # Limit to 10 for comparison
            status_icon = "✅" if operator['phase'] == 'Succeeded' else "❌"
            
            op_name = operator['name']
            if 'OpenShift' in op_name:
                op_name = op_name.replace('OpenShift ', 'OCP ')
            if 'Red Hat' in op_name:
                op_name = op_name.replace('Red Hat ', 'RH ')
            op_name = op_name.replace('Operator', 'Op').replace('operator', 'op')
            
            ns_short = operator['namespace'].replace('openshift-', '').replace('operator-', '')[:15]
            
            operator_table.append([
                op_name[:20],
                ns_short,
                status_icon
            ])
        
        print(tabulate(operator_table,
                     headers=['Operator', 'Namespace', 'St'],
                     showindex=False, tablefmt="grid"))
        
        if len(csv_data) > 10:
            print(f"... and {len(csv_data) - 10} more operators")

    def _display_compact_volume_attachments(self, attachments_data: List[Dict], pv_data: Dict) -> None:
        """Display volume attachments in compact format for comparison."""
        if not attachments_data:
            return
            
        attachment_table = []
        for attachment in attachments_data[:10]:  # Limit to 10 for comparison
            # Get claim name from PV data
            pv_name = attachment.get('pv_name', 'Unknown')
            pv_info = pv_data.get(pv_name, {})
            claim_name = pv_info.get('claim_name', 'Unknown')
            claim_short = claim_name[:25] + "..." if len(claim_name) > 28 else claim_name
            
            node_name = attachment.get('node_name', 'Unknown')
            node_short = node_name.replace('srvmocp', '').replace('mgmt', '')[:10]
            
            status_icon = "✅" if attachment.get('attached', False) else "❌"
            
            attachment_table.append([
                claim_short,
                node_short,
                status_icon
            ])
        
        print(tabulate(attachment_table,
                     headers=['Claim Name', 'Node', 'Status'],
                     showindex=False, tablefmt="grid"))
        
        if len(attachments_data) > 10:
            print(f"... and {len(attachments_data) - 10} more attachments")


def main():
    """Main function to run the archive analyzer."""
    # Parse command line arguments
    parser = argparse.ArgumentParser(
        description='OpenShift Archive Analyzer - Analyze OpenShift must-gather archive files or directories',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python m-pact.py                           # Interactive mode
  python m-pact.py -f must-gather.tar.gz     # Analyze must-gather archive
  python m-pact.py -f must-gather-dir/       # Analyze uncompressed must-gather directory
  python m-pact.py -c archive1.tar.gz archive2.tar.gz    # Compare two archives
  python m-pact.py -c directory1/ directory2/            # Compare two directories  
  python m-pact.py -c archive.tar.gz directory/          # Compare archive vs directory
  python m-pact.py --file sample.tgz         # Long form option
  python m-pact.py -f archive.zip            # Analyze zip archive
        """
    )
    
    # Create mutually exclusive group for single analysis vs comparison
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '-f', '--file',
        type=str,
        help='Path to the must-gather archive file or uncompressed directory to analyze',
        metavar='FILE'
    )
    group.add_argument(
        '-c', '--compare', 
        nargs=2, 
        metavar=('SOURCE1', 'SOURCE2'),
        help='Compare two must-gather sources (archives or directories - can mix types)'
    )
    
    parser.add_argument(
        '--no-optimizations',
        action='store_true',
        help='Disable performance optimizations (process all files)'
    )
    
    args = parser.parse_args()
    
    print("OpenShift Archive Analyzer")
    print("="*50)
    
    # Handle comparison vs single analysis mode
    if args.compare:
        # Comparison mode
        source_a, source_b = args.compare
        print(f"🔍 Comparison mode:")
        print(f"📄 Source A: {source_a}")
        print(f"📄 Source B: {source_b}")
        
        # Check if both sources exist
        for source in [source_a, source_b]:
            if not Path(source).exists():
                print(f"❌ Error: Source '{source}' not found.")
                print("Please check the paths and try again.")
                return
        
        # Prepare configuration for comparison
        config = {}
        if args.no_optimizations:
            config['enable_optimizations'] = False
            print("✅ Performance optimizations disabled via command line")
        else:
            config['enable_optimizations'] = True
        
        print("🚀 Starting comparison...")
        print("--------------------------------------------------")
        
        try:
            comparator = MustGatherComparator(config)
            comparator.compare_sources(source_a, source_b)
        except KeyboardInterrupt:
            print("\n\n⚠️  Comparison interrupted by user")
        except Exception as e:
            print(f"❌ Error during comparison: {e}")
            logger.exception("Full error details:")
        
        return
    
    # Single analysis mode
    if args.file:
        file_path = args.file.strip()
        print(f"📁 Using source: {file_path}")
        
        # Check if source exists early
        if not Path(file_path).exists():
            print(f"❌ Error: Source '{file_path}' not found.")
            print("Please check the path and try again.")
            return
    else:
        print("Please type the full path of the must-gather archive file or directory")
        print("Supported formats: .tar.gz, .tgz, .zip, or uncompressed directories")
        file_path = input("File path: ").strip()
        
        # Remove quotes if present
        file_path = file_path.strip('"\'')
    
    # Handle configuration
    config = {}
    
    if args.no_optimizations:
        config['enable_optimizations'] = False
        print("✅ Performance optimizations disabled via command line")
    
    print(f"\n🚀 Starting analysis...")
    print("-" * 50)
    
    analyzer = ArchiveAnalyzer(config)
    try:
        analyzer.analyze_file(file_path)
    except FileNotFoundError:
        print(f"❌ Error: File '{file_path}' not found.")
        print("Please check the file path and try again.")
    except ValueError as e:
        print(f"❌ Error: {e}")
        print("Please ensure the file is a valid must-gather archive.")
    except Exception as e:
        print(f"❌ Error analyzing file: {e}")
        logger.exception("Full error details:")


if __name__ == "__main__":
    main()
