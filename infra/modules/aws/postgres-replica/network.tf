data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  selected_az = var.availability_zone != "" ? var.availability_zone : data.aws_availability_zones.available.names[0]
}

resource "aws_vpc" "data" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = merge(var.tags, {
    Name = "solidarytech-aws-data-vpc"
  })
}

resource "aws_internet_gateway" "data" {
  vpc_id = aws_vpc.data.id

  tags = merge(var.tags, {
    Name = "solidarytech-aws-data-igw"
  })
}

resource "aws_subnet" "pg_replica" {
  vpc_id                  = aws_vpc.data.id
  cidr_block              = var.subnet_cidr
  availability_zone       = local.selected_az
  map_public_ip_on_launch = var.associate_public_ip_address

  tags = merge(var.tags, {
    Name = "solidarytech-aws-pg-replica-subnet"
  })
}

resource "aws_route_table" "pg_replica" {
  vpc_id = aws_vpc.data.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.data.id
  }

  tags = merge(var.tags, {
    Name = "solidarytech-aws-pg-replica-rt"
  })
}

resource "aws_route_table_association" "pg_replica" {
  subnet_id      = aws_subnet.pg_replica.id
  route_table_id = aws_route_table.pg_replica.id
}

resource "aws_security_group" "pg_replica" {
  name        = "solidarytech-sg-pg-replica"
  description = "Restringe TCP/5432 exclusivamente aos CIDRs autorizados da OCI e a sub-rede interna AWS"
  vpc_id      = aws_vpc.data.id

  ingress {
    description = "PostgreSQL 15 via SSL/TLS a partir dos CIDRs autorizados da OCI"
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = var.oci_authorized_cidrs
  }

  ingress {
    description = "PostgreSQL 15 via SSL/TLS a partir da sub-rede interna AWS"
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = [var.subnet_cidr]
  }

  egress {
    description = "Replicacao logica PostgreSQL via SSL/TLS para o primario autorizado da OCI"
    from_port   = var.oci_primary_pg_port
    to_port     = var.oci_primary_pg_port
    protocol    = "tcp"
    cidr_blocks = var.oci_authorized_cidrs
  }

  egress {
    description = "HTTPS para repositorios de pacotes, SSM Session Manager e AWS APIs"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "HTTP para espelhos de pacotes Ubuntu durante bootstrap"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Resolucao DNS interna da VPC (UDP)"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    description = "Resolucao DNS interna da VPC (TCP)"
    from_port   = 53
    to_port     = 53
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  tags = merge(var.tags, {
    Name = "solidarytech-sg-pg-replica"
  })
}
