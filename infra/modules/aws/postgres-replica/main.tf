data "aws_ami" "ubuntu_2204" {
  count       = var.ami_id == "" ? 1 : 0
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

locals {
  resolved_ami_id = var.ami_id != "" ? var.ami_id : data.aws_ami.ubuntu_2204[0].id
  pg_replica_user_data_base64 = base64gzip(templatefile("${path.module}/templates/postgres-replica-userdata.sh.tftpl", {
    aws_region                 = var.aws_region
    internal_allowed_cidrs     = local.internal_allowed_cidrs
    oci_authorized_cidrs       = var.oci_authorized_cidrs
    oci_primary_pg_host        = var.oci_primary_pg_host
    oci_primary_pg_port        = var.oci_primary_pg_port
    oci_primary_pg_user        = var.oci_primary_pg_user
    oci_primary_pg_sslmode     = var.oci_primary_pg_sslmode
    replication_secret_arn     = var.replication_secret_arn
    configure_subscription_b64 = filebase64("${path.module}/templates/configure-subscription.sh")
    promote_replica_script_b64 = filebase64("${path.module}/templates/promote-replica.sh")
  }))
}

resource "aws_instance" "pg_replica" {
  ami                         = local.resolved_ami_id
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public[0].id
  vpc_security_group_ids      = [aws_security_group.pg_replica.id]
  associate_public_ip_address = var.associate_public_ip_address
  iam_instance_profile        = var.lab_instance_profile_name

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_size_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data_base64            = local.pg_replica_user_data_base64
  user_data_replace_on_change = false

  lifecycle {
    precondition {
      condition     = length(local.pg_replica_user_data_base64) <= 16384
      error_message = "O payload user_data_base64 comprimido com gzip excede o limite seguro de 16384 bytes para EC2."
    }
  }

  tags = merge(var.tags, {
    Name        = "solidarytech-aws-pg-replica"
    Role        = "PostgreSQL-15-Logical-Replica"
    LabRoleUsed = var.lab_role_arn
  })
}

resource "aws_ebs_volume" "pg_data" {
  # Vincula a AZ à sub-rede (não à EC2) para que destroy-finops remova apenas
  # a instância EC2 paga mantendo o volume EBS GP3 com os dados preservados.
  availability_zone = aws_subnet.public[0].availability_zone
  size              = var.data_volume_size_gb
  type              = "gp3"
  iops              = var.data_volume_iops
  throughput        = var.data_volume_throughput_mbps
  encrypted         = true

  tags = merge(var.tags, {
    Name = "solidarytech-aws-pg-replica-data"
  })
}

resource "aws_volume_attachment" "pg_data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.pg_data.id
  instance_id = aws_instance.pg_replica.id
}
