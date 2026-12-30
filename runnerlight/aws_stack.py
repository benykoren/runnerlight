"""The CloudFormation template for `runnerlight aws up`: everything it makes in an account is in this file.

One small machine runs GitLab's runner and Runnerlight. It has no open port. Job machines come and go in one group;
only the manager can connect to them, and they have no rights in the account.
"""
import json

# Job machines start from plain Amazon Linux, so nobody has to prepare an image.
# The socket is given to the login user directly: a connection made before Docker was ready still gets in.
JOB_START = """#!/bin/bash
set -eu
mkdir -p /etc/systemd/system/docker.socket.d
printf '[Socket]\\nSocketGroup=ec2-user\\n' >/etc/systemd/system/docker.socket.d/runnerlight.conf
command -v docker >/dev/null || for try in 1 2 3 4 5; do dnf install -y docker && break; sleep 5; done
systemctl enable --now docker
chgrp ec2-user /var/run/docker.sock
"""
JOB_READY = "for i in $(seq 150); do docker info >/dev/null 2>&1 && exit 0; sleep 2; done; exit 1"

# The manager asks its bucket for work every two minutes. Nothing connects to it from outside.
MANAGER_START = """#!/bin/bash
set -eu
mkdir -p /opt/runnerlight-aws
cat >/opt/runnerlight-aws/look <<'SH'
#!/bin/bash
set -eu
aws s3 cp --only-show-errors s3://${Bucket}/setup/manager.py /opt/runnerlight-aws/manager.py.new
mv /opt/runnerlight-aws/manager.py.new /opt/runnerlight-aws/manager.py
exec python3 /opt/runnerlight-aws/manager.py
SH
chmod 700 /opt/runnerlight-aws/look
cat >/etc/systemd/system/runnerlight-aws.service <<'UNIT'
[Service]
Type=oneshot
Environment=HOME=/root AWS_REGION=${AWS::Region} AWS_DEFAULT_REGION=${AWS::Region} RUNNERLIGHT_BUCKET=${Bucket} RUNNERLIGHT_SETUP=${Setup}
ExecStart=/opt/runnerlight-aws/look
TimeoutStartSec=1200
UNIT
cat >/etc/systemd/system/runnerlight-aws.timer <<'UNIT'
[Timer]
OnBootSec=5
OnUnitInactiveSec=120
AccuracySec=5
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now runnerlight-aws.timer
"""


def ref(name):
    return {"Ref": name}


def sub(text):
    return {"Fn::Sub": text}


def att(name, what):
    return {"Fn::GetAtt": [name, what]}


def allow(actions, resources, condition=None):
    out = {"Effect": "Allow", "Action": actions, "Resource": resources}
    if condition:
        out["Condition"] = condition
    return out


def template():
    name = sub("${AWS::StackName}")
    tags = [{"Key": "runnerlight", "Value": name}]
    machine = {"HttpTokens": "required", "HttpPutResponseHopLimit": 1}
    disk = lambda size: [{"DeviceName": "/dev/xvda", "Ebs": {
        "VolumeSize": size, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}}]
    everywhere = [{"IpProtocol": "-1", "CidrIp": "0.0.0.0/0", "Description": "To GitLab, AWS and image registries"}]
    choice = {"LaunchTemplateId": ref("JobTemplate"), "Version": att("JobTemplate", "LatestVersionNumber")}
    text = lambda **more: dict({"Type": "String"}, **more)
    resources = {
        "Bucket": {"Type": "AWS::S3::Bucket", "Properties": {
            "Tags": tags,
            "BucketEncryption": {"ServerSideEncryptionConfiguration": [{"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
            "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "BlockPublicPolicy": True,
                                               "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
            "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
            "LifecycleConfiguration": {"Rules": [
                {"Id": "old-cache", "Status": "Enabled", "Prefix": "cache/", "ExpirationInDays": 14},
                {"Id": "broken-uploads", "Status": "Enabled", "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 2}}]}}},
        "ManagerRole": {"Type": "AWS::IAM::Role", "Properties": {
            "Tags": tags,
            "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [{
                "Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": sub("ec2.${AWS::URLSuffix}")}}]},
            "Policies": [{"PolicyName": "runnerlight", "PolicyDocument": {"Version": "2012-10-17", "Statement": [
                allow(["s3:GetObject"], sub("${Bucket.Arn}/setup/*")),
                allow(["s3:PutObject"], sub("${Bucket.Arn}/status/*")),
                allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], sub("${Bucket.Arn}/cache/*")),
                allow(["s3:ListBucket"], att("Bucket", "Arn"), {"StringLike": {"s3:prefix": ["cache/*", "setup/*"]}}),
                allow(["ssm:GetParameter"], sub("arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter/runnerlight/${AWS::StackName}/*")),
                # What Session Manager needs, for `runnerlight aws open`, without its wide standard policy.
                allow(["ssm:UpdateInstanceInformation", "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel",
                       "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"], "*"),
                # What GitLab's AWS plugin asks for, limited to this group.
                allow(["autoscaling:SetDesiredCapacity", "autoscaling:TerminateInstanceInAutoScalingGroup"],
                      sub("arn:${AWS::Partition}:autoscaling:${AWS::Region}:${AWS::AccountId}:autoScalingGroup:*:autoScalingGroupName/${AWS::StackName}-jobs")),
                allow(["autoscaling:DescribeAutoScalingGroups", "ec2:DescribeInstances"], "*"),
                allow(["ec2-instance-connect:SendSSHPublicKey"], sub("arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:instance/*"),
                      {"StringEquals": {"ec2:ResourceTag/aws:autoscaling:groupName": sub("${AWS::StackName}-jobs")}}),
            ]}}]}},
        "ManagerProfile": {"Type": "AWS::IAM::InstanceProfile", "Properties": {"Roles": [ref("ManagerRole")]}},
        "ManagerNetwork": {"Type": "AWS::EC2::SecurityGroup", "Properties": {
            "GroupDescription": "Runnerlight manager: nothing may connect to it", "VpcId": ref("Vpc"),
            "SecurityGroupEgress": everywhere, "Tags": tags}},
        "JobNetwork": {"Type": "AWS::EC2::SecurityGroup", "Properties": {
            "GroupDescription": "Runnerlight job machines: only the manager may connect", "VpcId": ref("Vpc"),
            "SecurityGroupIngress": [{"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "Description": "The runner manager",
                                      "SourceSecurityGroupId": att("ManagerNetwork", "GroupId")}],
            "SecurityGroupEgress": everywhere, "Tags": tags}},
        "JobTemplate": {"Type": "AWS::EC2::LaunchTemplate", "Properties": {"LaunchTemplateData": {
            "ImageId": ref("JobImage"), "InstanceType": ref("JobType"), "SecurityGroupIds": [att("JobNetwork", "GroupId")],
            "MetadataOptions": machine, "BlockDeviceMappings": disk(ref("JobDisk")),
            "UserData": {"Fn::Base64": JOB_START}}}},
        "Jobs": {"Type": "AWS::AutoScaling::AutoScalingGroup", "Properties": {
            "AutoScalingGroupName": sub("${AWS::StackName}-jobs"), "MinSize": "0", "MaxSize": ref("JobMachines"),
            "VPCZoneIdentifier": ref("Subnets"), "NewInstancesProtectedFromScaleIn": True,
            "MixedInstancesPolicy": {
                "LaunchTemplate": {"LaunchTemplateSpecification": choice, "Overrides": [{"InstanceType": ref("JobType")}]},
                "InstancesDistribution": {"OnDemandBaseCapacity": 0,
                                          "OnDemandPercentageAboveBaseCapacity": {"Fn::If": ["Spot", 0, 100]},
                                          "SpotAllocationStrategy": "price-capacity-optimized"}},
            "Tags": [{"Key": "Name", "Value": sub("${AWS::StackName}-job"), "PropagateAtLaunch": True},
                     {"Key": "runnerlight", "Value": name, "PropagateAtLaunch": True}]}},
        "Manager": {"Type": "AWS::EC2::Instance", "Properties": {
            "ImageId": ref("ManagerImage"), "InstanceType": ref("ManagerType"), "IamInstanceProfile": ref("ManagerProfile"),
            "SubnetId": {"Fn::Select": [0, ref("Subnets")]}, "SecurityGroupIds": [att("ManagerNetwork", "GroupId")],
            "MetadataOptions": machine, "BlockDeviceMappings": disk(20),
            "UserData": {"Fn::Base64": sub(MANAGER_START)},
            "Tags": [{"Key": "Name", "Value": sub("${AWS::StackName}-manager")}] + tags}},
    }
    return json.dumps({
        "AWSTemplateFormatVersion": "2010-09-09", "Description": "Runnerlight: CI runners for GitLab",
        "Parameters": {
            "Vpc": text(Type="AWS::EC2::VPC::Id"), "Subnets": text(Type="List<AWS::EC2::Subnet::Id>"),
            "ManagerImage": text(Type="AWS::EC2::Image::Id"), "ManagerType": text(Default="t3.small"),
            "JobImage": text(Type="AWS::EC2::Image::Id"), "JobType": text(),
            "JobDisk": text(Type="Number", MinValue=10, MaxValue=2000), "JobMachines": text(Type="Number", MinValue=1, MaxValue=1000),
            "JobSpot": text(AllowedValues=["yes", "no"]), "Setup": text(Default="1", Description="Never changed: a change would replace the manager")},
        "Conditions": {"Spot": {"Fn::Equals": [ref("JobSpot"), "yes"]}},
        "Resources": resources,
        "Outputs": {"Bucket": {"Value": ref("Bucket")}, "Manager": {"Value": ref("Manager")}, "Jobs": {"Value": ref("Jobs")}}}, indent=1)
