import styled from "@emotion/styled";
import { Box } from "@mui/material";

export const ReportStack = styled.div`
  display: flex;
  flex-direction: column;
  gap: 16px;
`;

export const SummaryGrid = styled.div`
  display: grid;
  gap: 10px;
  grid-template-columns: repeat(3, minmax(0, 1fr));

  @media (max-width: 600px) {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
`;

export const MetricCard = styled(Box)`
  background: #f7f9fb;
  border: 1px solid #e0e6ec;
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
`;

export const PlotFrame = styled(Box)`
  background: #ffffff;
  border: 1px solid #e0e6ec;
  border-radius: 6px;
  padding: 12px;
`;

export const PlotSvg = styled.svg`
  display: block;
  height: auto;
  max-width: 100%;
  width: 100%;
`;

export const DetailCard = styled(Box)`
  background: #f9fafb;
  border: 1px solid #d9e2ec;
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 16px;
`;

export const CaveatNote = styled(Box)`
  background: #f4f7fa;
  border: 1px solid #d9e2ec;
  border-left: 3px solid #6b84a3;
  border-radius: 4px;
  padding: 8px 12px;
`;

export const LegendRow = styled.div`
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 8px;
`;

export const LegendItem = styled.span`
  align-items: center;
  color: #4a5568;
  display: inline-flex;
  font-size: 12px;
  gap: 6px;
`;

export const LegendSwatch = styled.span<{ color: string; ringed?: boolean }>`
  background: ${({ color }): string => color};
  border: ${({ ringed }): string =>
    ringed ? "2px solid #1e3a5f" : "1px solid rgba(0, 0, 0, 0.12)"};
  border-radius: 50%;
  display: inline-block;
  height: 10px;
  width: 10px;
`;
